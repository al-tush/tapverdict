#!/usr/bin/env python3
"""agent.py с поддельной моделью: все скрипты (Runner.sh) и ollama подменены в процессе."""
import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

# настоящие SDK, замки и переопределения конфига из окружения тесту не нужны
os.environ.update(HOME=str(helpers.tmpdir()), EMU_LOCK_DIR=str(helpers.tmpdir()))
for name in ("APP_PKG", "MP_REPO", "ANDROID_SERIAL"):
    os.environ.pop(name, None)
ADAPTER = helpers.make_adapter(plugins="def register(api):\n    pass\n", home_text="Items",
                               tree_hash_cmd=["tree-hash"], log_wrapper_re=r"^app: ")

from tapverdict import agent, config, verify  # noqa: E402
from tapverdict.plugins import REG  # noqa: E402

TREE = "abc123"


class Clock:
    """Время без ожидания: sleep двигает time."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        self.now += 0.01
        return self.now

    def sleep(self, s):
        self.now += s

    def strftime(self, *a):
        import time
        return time.strftime(*a)


class Device:
    """Подделка Runner.sh: отвечает за скрипты ядра, записывает вызовы."""

    def __init__(self, shot_dir):
        self.calls = []
        self.dir = Path(shot_dir)
        self.navs = []          # по строке вывода log.sh на каждый ui tap/key
        self.fail = {}          # подстрока команды -> (rc, вывод)
        self.build_hash = TREE
        self.dumps = None       # очередь выводов ui.py dump
        self.ime = "com.android.adbkeyboard/.AdbIME"
        self.fill_result = (0, "fill 'Поиск': совпало; способ adbkeyboard, попыток 1\nFILL " + json.dumps(
            {"status": "ok", "actual": "аспирин", "expect": "аспирин", "asserted": False, "how": "adbkeyboard", "tries": 1}))
        self.log_text = "с метки ep1\nstatus=ok done"

    def __call__(self, args, timeout=180):
        words = [Path(args[0]).name, *map(str, args[1:])]
        line = " ".join(words)
        self.calls.append(line)
        for key, res in self.fail.items():
            if key in line:
                return res
        if words[0] == "tree-hash":
            return 0, TREE + "\n"
        if words[0] == "app.sh":
            if words[1] == "build":
                return 0, "building\nok /x/app.apk"
            if words[1] == "install":
                return 0, "installed"
            return 0, "started pid=42"
        if words[0] == "screen.sh":
            if "--shot" in words:
                png = self.dir / f"{words[1]}.png"
                png.write_bytes(b"png")
                return 0, f"снимок {png}"
            return 0, "экран: главная"
        if words[0] == "log.sh":
            if words[1] == "since" and "--full" in words:
                return 1, self.log_text
            if words[1] == "since" and "--all" in words:
                return 0, self.navs.pop(0) if self.navs else ""
            return 0, "лог пуст"
        if "logcat" in line:
            return 0, helpers.build_line(self.build_hash) if self.build_hash else "nothing"
        dst = re.search(r'ui\.py dump --json > "([^"]+)"', line)
        if dst:
            Path(dst.group(1)).write_text(json.dumps(
                {"w": 100, "h": 900, "nodes": [{"label": "Items", "y0": 1}]}))
            return 0, ""
        if "ui.py fill" in line:
            return self.fill_result
        if "default_input_method" in line:
            return 0, self.ime
        if "dumpsys input_method" in line:
            return 0, "  mInputShown=true"
        if "ui.py dump" in line:
            if self.dumps:
                return 0, self.dumps.pop(0)
            return 0, "0 | Items"
        return 0, "ok"

    def count(self, sub):
        return sum(sub in c for c in self.calls)


def args(**kw):
    a = dict(model="m", eye="eye-a", eye2="eye-b", owner="o", max_turns=6, num_ctx=1000, nudge_turn=0,
             no_repeat=False, repeat=0, build=False, apk=None, target=None, task=str(ADAPTER / "tasks" / "t.md"))
    a.update(kw)
    return argparse.Namespace(**a)


def item(**kw):
    it = {"id": "1", "name": "list", "body": "Open the item.", "looks": [], "prep": [], "skip": None}
    it.update(kw)
    return it


def call(tool, **a):
    return {"function": {"name": tool, "arguments": a}}


def says(*calls, content=""):
    return {"message": {"content": content, "tool_calls": list(calls)}, "prompt_eval_count": 10, "eval_count": 5}


def verdict(result="pass", evidence=("1.2",), note="n"):
    return call("verdict", result=result, evidence=list(evidence), note=note)


TAP = call("ui", action="tap", arg="Open")


class Model:
    def __init__(self, *replies):
        self.replies, self.seen, self.tools = list(replies), [], None

    def __call__(self, model, messages, timeout, tools, num_ctx=0):
        self.seen.append(json.loads(json.dumps(messages)))
        self.tools = tools
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, Exception):
            raise r
        return r

    def texts(self):
        return [m["content"] for m in self.seen[-1]]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = helpers.tmpdir()
        self.dev = Device(helpers.tmpdir())
        p = mock.patch.object(agent, "time", Clock())
        p.start()
        self.addCleanup(p.stop)

    def runner(self, ep="1", **kw):
        run = agent.Runner(args(**kw), self.tmp)
        run.sh = self.dev
        run.ep = ep
        return run

    def steps(self):
        p = self.tmp / "steps.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()]

    def episode(self, *replies, it=None, run=None, **kw):
        run = run or self.runner(**kw)
        model = Model(*replies)
        with mock.patch.object(agent, "chat", model):
            v, usage = agent.episode(run, "common notes", it or item(), run.a, "1")
        return v, usage, model


class ParseTask(unittest.TestCase):
    def setUp(self):
        self.path = helpers.tmpdir() / "t.md"
        self.path.write_text("""# Demo list

## Общее
Shared notes.

## Подготовка
grant camera

## Пункт 1: details
Подготовка пункта: network off; ui tap «Open» → push ItemScreen
Check it. look: «Is it shown?» and look: «Is it red?»
Сверка: возврат BACK → /

## Пункт 2b: manual
Агент: не выполняет - needs a human
""")

    def test_title_common_items(self):
        title, common, items = agent.parse_task(self.path)
        self.assertEqual((title, common), ("Demo list", "Shared notes."))
        self.assertEqual([(i["id"], i["name"]) for i in items], [("1", "details"), ("2b", "manual")])

    def test_hidden_lines_and_extracted_fields(self):
        first, second = agent.parse_task(self.path)[2]
        self.assertNotIn("Сверка", first["body"])
        self.assertNotIn("Подготовка пункта", first["body"])
        self.assertEqual(first["prep"], ["network off", "ui tap «Open» → push ItemScreen"])
        self.assertEqual(first["looks"], ["Is it shown?", "Is it red?"])
        self.assertIsNone(first["skip"])
        self.assertEqual(second["skip"], "needs a human")

    def test_dry_run_prints_episodes_without_creating_run(self):
        out = io.StringIO()
        runs = helpers.tmpdir() / "runs"
        with mock.patch.object(sys, "argv", ["agent.py", "--task", str(self.path), "--dry", "--items", "2b"]), \
                mock.patch.object(config.load(), "runs_dir", str(runs)), contextlib.redirect_stdout(out):
            agent.main()
        self.assertIn("Demo list: 1 пунктов", out.getvalue())
        self.assertIn("2b manual - пропуск: needs a human", out.getvalue())
        self.assertFalse(runs.exists())


class Helpers(unittest.TestCase):
    def test_log_substrings(self):
        self.assertEqual(agent.log_substrings("app: «first», ids=1,2, 'x'"), ["first", "ids=1,2", "x"])
        self.assertEqual(agent.log_substrings(None), [])

    def test_ere_escape_matches_literally_in_grep(self):
        raw = "a.b[0] (x)+? {1}|^$ \\ *"
        r = subprocess.run(["grep", "-cE", agent.ere_escape(raw)], input=f"{raw}\naXb0 x\n",
                           capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "1")

    def test_look_tool_only_with_item_questions(self):
        self.assertNotIn("look", [t["name"] for t in agent.tools_for(item())])
        tools = {t["name"]: t for t in agent.tools_for(item(looks=["Q?"]))}
        self.assertEqual(tools["look"]["parameters"]["properties"]["question"]["enum"], ["Q?"])
        self.assertNotIn("enum", next(t for t in agent.TOOLS if t["name"] == "look")["parameters"]["properties"]["question"])

    def test_plugin_action_placed_after_named_tool(self):
        with mock.patch.dict(REG.actions, clear=True):
            REG.action("probe", {"name": "probe"}, None, after="ui")
            names = [t["name"] for t in agent.all_tools()]
        self.assertEqual(names.index("probe"), names.index("ui") + 1)

    def test_text_verdict(self):
        v = agent.text_verdict('verdict: result pass, evidence ["1.2", "1.3"], note "all good"')
        self.assertEqual(v, {"result": "pass", "evidence": ["1.2", "1.3"], "note": "all good"})
        self.assertEqual(agent.text_verdict("ok\n**Verdict blocked**")["result"], "blocked")
        self.assertIsNone(agent.text_verdict("иначе переходи к verdict blocked"))
        self.assertIsNone(agent.text_verdict(None))

    def test_chat_request_body(self):
        seen = {}

        def fake(req, timeout):
            seen.update(json.loads(req.data), timeout=timeout)
            return io.BytesIO(b'{"message": {"content": "hi"}}')

        with mock.patch.object(agent.urllib.request, "urlopen", fake):
            r = agent.chat("m", [], 5, [{"name": "screen"}], 2048)
        self.assertEqual(r["message"]["content"], "hi")
        self.assertEqual(seen["tools"], [{"type": "function", "function": {"name": "screen"}}])
        self.assertEqual((seen["options"]["num_ctx"], seen["options"]["num_predict"], seen["stream"]),
                         (2048, agent.NUM_PREDICT, False))


class StepsAndCalls(Base):
    def test_sh_env_output_and_timeout(self):
        run = agent.Runner(args(owner="me"), self.tmp)
        run.ep, run.n = "3", 4
        rc, out = run.sh(["/bin/sh", "-c", 'echo "$EMU_STEP $EMU_OWNER"; echo err >&2; exit 3'])
        self.assertEqual((rc, out), (3, "3.5 me\nerr"))
        self.assertEqual(run.sh(["/bin/sleep", "5"], timeout=0.1)[0], 124)

    def test_step_journal_numbering_and_limits(self):
        run = self.runner()
        sid, text = run.step("screen", {"dump": True}, 1, "x" * 5000, {"nav": []})
        self.assertEqual(sid, "1.1")
        self.assertEqual(text, "[шаг 1.1] rc=1\n" + "x" * agent.OUT_LIMIT)
        self.assertEqual(run.step("log", {}, 0, "y")[0], "1.2")
        first = self.steps()[0]
        self.assertEqual((first["tool"], first["rc"], len(first["out"]), first["nav"]), ("screen", 1, 4000, []))

    def test_step_copies_shot_with_dump(self):
        src = self.dev.dir / "a.png"
        src.write_bytes(b"1")
        (self.dev.dir / "a.ui.json").write_text("{}")
        self.runner().step("screen", {}, 0, f"снимок {src}")
        self.assertEqual(self.steps()[0]["shots"], ["shots/1.1_a.png"])
        src.write_bytes(b"2")
        self.assertEqual((self.tmp / "shots" / "1.1_a.png").read_bytes(), b"1")
        self.assertTrue((self.tmp / "shots" / "1.1_a.ui.json").is_file())

    def test_ui_tap_records_navigation_and_dump(self):
        line = helpers.nav_line("push", "ItemScreen", "/")
        self.dev.navs = [line]
        sid, text = self.runner().call("ui", {"action": "tap", "arg": "Open"})
        rec = self.steps()[0]
        self.assertEqual(rec["nav"], [line])
        self.assertEqual(rec["nav_dump"], f"shots/{sid}_nav.ui.json")
        self.assertTrue((self.tmp / rec["nav_dump"]).is_file())
        self.assertNotIn("ItemScreen", text)

    def test_ui_exact_is_passed_to_ui_py(self):
        self.runner().call("ui", {"action": "tap", "arg": "Open", "exact": True})
        self.assertIn("session.sh run ui.py tap Open --exact", self.dev.calls)
        self.runner().call("ui", {"action": "tap", "arg": "Open"})
        self.assertIn("session.sh run ui.py tap Open", self.dev.calls)

    def test_nav_dump_retries_once_then_gives_up(self):
        self.dev.fail = {"ui.py dump --json": (1, "fail")}
        self.assertIsNone(self.runner().nav_dump("1.1"))
        self.assertEqual(self.dev.count("ui.py dump --json"), 2)

    def test_ui_dump_is_cut_to_30_lines(self):
        self.dev.dumps = ["\n".join(map(str, range(50)))]
        self.runner().call("ui", {"action": "dump"})
        self.assertEqual(len(self.steps()[0]["out"].splitlines()), 30)

    def test_log_since_filter_is_literal(self):
        _, text = self.runner().call("log", {"what": "since", "arg": "a.b, c"})
        self.assertIn("log.sh since ep1 --max 25 --grep a\\.b|c", self.dev.calls)
        self.assertIn("фильтр (подстроки): a.b; c", text)
        self.runner().call("log", {"what": "errors"})
        self.assertIn("log.sh errors --since ep1", self.dev.calls)

    def test_unknown_tool_leaves_no_step(self):
        sid, text = self.runner().call("nope", {})
        self.assertIsNone(sid)
        self.assertIn("неизвестный инструмент", text)
        self.assertFalse((self.tmp / "steps.jsonl").exists())

    def test_plugin_action(self):
        with mock.patch.dict(REG.actions, clear=True):
            REG.action("probe", {"name": "probe"}, lambda run, a: (0, f"got {a['x']}"))
            self.runner().call("probe", {"x": 7})
        self.assertEqual((self.steps()[0]["tool"], self.steps()[0]["out"]), ("probe", "got 7"))

    def look(self, answers, question="Is it shown?"):
        run = self.runner()
        run.looks = ["Is it shown?"]
        asked = []

        def eye(model, prompt, img, timeout):
            asked.append(model)
            a = answers[model]
            if isinstance(a, Exception):
                raise a
            return a

        with mock.patch.object(agent, "ask_vlm", eye), mock.patch.object(agent, "img_b64", lambda *a: "x"):
            run.call("look", {"question": question})
        return self.steps()[-1], asked

    def test_look_agreeing_eyes(self):
        rec, asked = self.look({"eye-a": "Yes.", "eye-b": "да"}, "is it")
        self.assertTrue(rec["out"].startswith("yes "))
        self.assertEqual((rec["rc"], rec["eyes"], rec["ime_shown"], asked), (0, ["yes", "yes"], True, ["eye-a", "eye-b"]))
        self.assertEqual(rec["args"], {"question": "Is it shown?"})

    def test_look_disagreement_and_model_error(self):
        for answers in ({"eye-a": "yes", "eye-b": "no"}, {"eye-a": "no", "eye-b": RuntimeError("down")}):
            rec, _ = self.look(answers)
            self.assertTrue(rec["out"].startswith("? "), rec["out"])
            self.assertEqual(rec["rc"], 1)

    def test_look_foreign_question_is_refused(self):
        rec, asked = self.look({}, "Is it green?")
        self.assertEqual((rec["rc"], asked), (2, []))
        self.assertEqual(self.dev.calls, [])


class Preparation(Base):
    def test_success_waits_for_push(self):
        self.dev.navs = ["", helpers.nav_line("push", "ItemScreen", "/")]
        ok, text, sids = self.runner().item_prep(["network off", "ui tap «Open» → push ItemScreen"])
        self.assertTrue(ok, text)
        self.assertEqual(sids, ["1.1", "1.2", "1.3"])
        self.assertIn("открыт экран ItemScreen", text)
        self.assertIn("session.sh run prep.py --item network off", self.dev.calls)
        self.assertEqual({s["args"]["by"] for s in self.steps()}, {"обвязка"})

    def test_missing_push_after_two_attempts(self):
        ok, text, sids = self.runner().item_prep(["ui tap «Open» → push ItemScreen", "network off"])
        self.assertFalse(ok)
        self.assertEqual(len(sids), 2)
        self.assertIn("нет перехода push ItemScreen", text)
        self.assertEqual(self.dev.count("prep.py"), 0)

    def test_failed_device_step_and_unparsed_ui(self):
        self.dev.fail = {"prep.py --item": (1, "prep FAIL: nope")}
        ok, text, sids = self.runner().item_prep(["network off"])
        self.assertEqual((ok, sids), (False, ["1.1"]))
        self.assertIn("prep FAIL: nope", text)
        ok, text, sids = self.runner().item_prep(["ui swipe up"])
        self.assertEqual((ok, sids), (False, []))
        self.assertIn("не разобрано", text)

    def test_broken_prep_is_counted_in_a_row_and_reset_by_success(self):
        broken, cmds = {}, ["cart one", "mock a", "ui tap «Open»"]
        agent.note_prep(broken, cmds, ("cart one",))
        self.assertIsNone(agent.broken_prep(broken, cmds))
        agent.note_prep(broken, cmds, None)
        agent.note_prep(broken, cmds, ("cart one",))
        self.assertIsNone(agent.broken_prep(broken, cmds))
        agent.note_prep(broken, cmds, ("cart one",))
        self.assertEqual(agent.broken_prep(broken, ["cart one", "mock b"]), ("cart one",))
        self.assertIsNone(agent.broken_prep(broken, ["mock a"]))

    def test_same_step_after_different_steps_is_not_shared(self):
        broken = {}
        for _ in range(2):
            agent.note_prep(broken, ["mock a", "wait x"], ("mock a", "wait x"))
        self.assertIsNone(agent.broken_prep(broken, ["mock b", "wait x"]))

    def test_item_prep_reports_failed_prefix(self):
        run = self.runner()
        self.dev.fail = {"prep.py --item network off": (1, "prep FAIL")}
        run.item_prep(["network on", "network off"])
        self.assertEqual(run.prep_failed, ("network on", "network off"))
        self.dev.fail = {}
        run.item_prep(["network off"])
        self.assertIsNone(run.prep_failed)

    def test_failed_fill_is_a_broken_preparation(self):
        run = self.runner()
        run.item_prep(["ui fill ???"])
        self.assertEqual(run.prep_failed, ("ui fill ???",))
        run.outs["1.9"] = (1, "нет поля")
        run.do_fill = lambda entry, by: ("1.9", "")
        with mock.patch.object(agent, "parse_input", return_value={"operator": False}):
            run.item_prep(["ui fill x"])
        self.assertEqual(run.prep_failed, ("ui fill x",))

    def test_failed_prep_ends_episode_without_model(self):
        self.dev.fail = {"prep.py --item": (1, "prep FAIL")}
        v, usage, model = self.episode(says(verdict()), it=item(prep=["network off"]))
        self.assertEqual((v["result"], v["check"], usage["turns"]), ("не выполнено агентом", "обвязка", 0))
        self.assertEqual(model.seen, [])

    def test_prep_result_is_shown_and_citable(self):
        v, _, model = self.episode(says(verdict("blocked", ["1.2"])), it=item(prep=["network off"]))
        self.assertIn("[шаг 1.2] network off - выполнено", model.seen[0][1]["content"])
        self.assertEqual(v["check"], "ok")


class BrokenPreparation(Base):
    def test_run_stops_restarting_after_two_identical_failures(self):
        task = helpers.tmpdir() / "broken.md"
        task.write_text("# Broken\n\n" + "".join(
            f"## Пункт {n}: item {n}\nText.\nПодготовка пункта: network off\n\n" for n in range(1, 5)))
        self.dev.fail = {"prep.py --item": (1, "prep FAIL: nope")}
        runs, out = helpers.tmpdir() / "runs", io.StringIO()
        argv = ["agent.py", "--task", str(task), "--retries", "1", "--keep-session", "--no-audit"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(config.load(), "runs_dir", str(runs)), \
                mock.patch.object(agent.Runner, "sh", lambda _self, *a, **k: self.dev(*a, **k)), \
                mock.patch.object(agent, "build_and_check", return_value=None), \
                mock.patch.object(agent, "time", Clock()), contextlib.redirect_stdout(out):
            agent.main()
        self.assertEqual(self.dev.count("force-stop"), 2)
        self.assertEqual(out.getvalue().count("не запускался"), 3)


class RestoreAndSnapshots(Base):
    def test_reset_restores_then_restarts_and_marks_log(self):
        self.dev.dumps = ["", "0 | Items"]
        _, text = self.runner().reset()
        order = [next(i for i, c in enumerate(self.dev.calls) if k in c)
                 for k in ("prep.py --restore", "force-stop com.example.demo", "app.sh start", "log.sh mark ep1")]
        self.assertEqual(order, sorted(order))
        self.assertIn("log.sh mark screen", self.dev.calls)
        self.assertIn("дерево UI есть", text)

    def test_reset_reports_empty_tree(self):
        self.dev.dumps = [""] * 10000
        _, text = self.runner().reset()
        self.assertIn("дерево UI ПУСТО", text)

    def test_restore_failure_is_warned(self):
        self.dev.fail = {"--restore": (1, "boom")}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.runner().restore()
        self.assertIn("ВНИМАНИЕ: восстановление: boom", out.getvalue())

    def test_final_state_collects_only_what_clauses_need(self):
        self.runner().final_state(["человек: check"])
        self.assertEqual(self.dev.calls, [])
        run = self.runner()
        run.final_state(["внизу «End»", "в логе «done»"])
        steps = {s["tool"]: s for s in self.steps()}
        self.assertEqual(set(steps), {"final", "final_log", "bottom"})
        self.assertEqual(steps["final_log"]["rc"], 0)
        self.assertEqual((self.tmp / steps["final_log"]["log"]).read_text(), self.dev.log_text)
        self.assertTrue(steps["bottom"]["shots"])
        # дерево не меняется - два свайпа достаточно
        self.assertEqual(self.dev.count("ui.py swipe up"), 2)

    def test_final_state_failures(self):
        self.dev.log_text = "no mark"
        self.dev.fail = {"screen.sh": (0, "no picture")}
        self.runner().final_state(["на экране «X»", "в логе «y»"])
        self.assertEqual([(s["tool"], s["rc"]) for s in self.steps()], [("final", 1), ("final_log", 1)])


class Episode(Base):
    def test_verdict_with_evidence(self):
        v, usage, model = self.episode(says(TAP), says(verdict()))
        self.assertEqual((v["result"], v["evidence"], v["check"]), ("pass", ["1.2"], "ok"))
        self.assertEqual(usage, {"prompt": 10, "out": 10, "turns": 2})
        first = model.seen[0]
        self.assertIn("common notes", first[1]["content"])
        self.assertIn("Open the item.", first[1]["content"])
        self.assertEqual([m["role"] for m in first], ["system", "user"])

    def test_string_arguments_and_step_word_in_evidence(self):
        tap = {"function": {"name": "ui", "arguments": json.dumps({"action": "tap", "arg": "Open"})}}
        v, _, _ = self.episode(says(tap, verdict(evidence=["шаг 1.2"])))
        self.assertEqual((v["evidence"], v["check"]), (["1.2"], "ok"))

    def test_bad_evidence_asked_once_then_flagged(self):
        v, usage, model = self.episode(says(TAP), says(verdict(evidence=["9.9"])))
        self.assertEqual(usage["turns"], 3)
        self.assertTrue(v["check"].startswith("без доказательств"), v["check"])
        self.assertTrue(any("evidence должно ссылаться" in t for t in model.texts()))

    def test_empty_evidence_corrected_on_second_try(self):
        v, _, _ = self.episode(says(TAP), says(verdict(evidence=[])), says(verdict()))
        self.assertEqual(v["check"], "ok")

    def test_evidence_to_failed_or_weak_step_is_doubtful(self):
        for res in ((1, "no element"), (0, "таймаут 5 с")):
            self.dev.fail = {"ui.py tap": res}
            v, _, _ = self.episode(says(TAP), says(verdict()))
            self.assertTrue(v["check"].startswith("сомнительно: шаги 1.2"), v["check"])

    def test_pass_without_screen_action_is_doubtful_blocked_is_not(self):
        screen = call("screen")
        v, _, _ = self.episode(says(screen), says(verdict("fail")))
        self.assertIn("без единого действия", v["check"])
        v, _, _ = self.episode(says(screen), says(verdict("blocked")))
        self.assertEqual(v["check"], "ok")

    def test_text_verdict_is_accepted(self):
        v, _, _ = self.episode(says(TAP), says(content='verdict: result fail, evidence ["1.2"], note "bad"'))
        self.assertEqual((v["result"], v["note"], v["check"]), ("fail", "bad", "ok"))
        self.assertTrue(self.steps()[-1]["verdict_text"])

    def test_two_empty_replies_block(self):
        v, usage, _ = self.episode(says())
        self.assertEqual((v["result"], usage["turns"]), ("blocked", agent.MAX_EMPTY))
        self.assertIn("пустых", v["note"])

    def test_text_between_empty_replies_resets_counter(self):
        v, usage, model = self.episode(says(), says(content="thinking"), says(), says(verdict("blocked", [])))
        self.assertEqual(v["result"], "blocked")
        self.assertNotIn("пустых", v["note"])
        self.assertIn("Продолжай инструментами; закончи пункт вызовом verdict.", model.texts())

    def test_turn_limit(self):
        v, usage, _ = self.episode(says(content="hmm"), max_turns=3)
        self.assertEqual((v["result"], v["note"], usage["turns"]), ("blocked", "лимит 3 ходов без verdict", 3))

    def test_call_limit(self):
        n = iter(range(1000))
        replies = [says(*[call("log", what="count", arg=str(next(n))) for _ in range(3)]) for _ in range(10)]
        v, _, _ = self.episode(*replies, max_turns=20)
        self.assertIn(f"больше {agent.MAX_CALLS} вызовов", v["note"])
        self.assertEqual(self.dev.count("log.sh count"), agent.MAX_CALLS)

    def test_only_first_three_calls_per_turn(self):
        calls = [call("log", what="count", arg=str(i)) for i in range(5)]
        _, _, model = self.episode(says(*calls), says(verdict("blocked", ["1.2"])))
        self.assertEqual(self.dev.count("log.sh count"), 3)
        self.assertTrue(any("остальные отброшены" in t for t in model.texts()))

    def test_third_identical_call_not_executed(self):
        _, _, model = self.episode(says(TAP), says(TAP), says(TAP), says(verdict()))
        self.assertEqual(self.dev.count("ui.py tap Open"), 2)
        self.assertTrue(any("Третий одинаковый" in t for t in model.texts()))

    def test_no_repeat_skips_reads_until_ui_action(self):
        read = call("log", what="count", arg="a")
        self.episode(says(read), says(call("screen")), says(read), says(TAP), says(read),
                     says(verdict("blocked", ["1.2"])), no_repeat=True, max_turns=8)
        self.assertEqual(self.dev.count("log.sh count"), 2)

    def test_nudge_message_on_given_turn(self):
        _, _, model = self.episode(says(content="hmm"), nudge_turn=2, max_turns=3)
        nudged = [any("Идёт ход 2 из 3" in m["content"] for m in seen) for seen in model.seen]
        self.assertEqual(nudged, [False, True, True])

    def test_model_error(self):
        v, _, _ = self.episode(OSError("refused"))
        self.assertEqual((v["result"], v["check"]), ("blocked", "обвязка"))
        self.assertIn("refused", v["note"])

    # agent.py:527 - модель шлёт "evidence": null (схема требует массив, но локальная модель не обязана
    # её соблюдать). Ждём вердикт «без доказательств», получаем TypeError, обрывающий прогон.
    def test_null_evidence_does_not_crash(self):
        v, _, _ = self.episode(says(call("verdict", result="blocked", evidence=None, note="n")))
        self.assertEqual(v["result"], "blocked")


class BuildAndCheck(Base):
    def test_build_install_check_prep(self):
        run = self.runner(build=True, target="lib/alt.dart")
        self.assertIsNone(agent.build_and_check(run, run.a))
        self.assertIn("app.sh build -t lib/alt.dart", self.dev.calls)
        self.assertIn("app.sh install /x/app.apk", self.dev.calls)
        self.assertIn(f"session.sh run prep.py {Path(run.a.task).resolve()}", self.dev.calls)
        self.assertEqual([s["tool"] for s in self.steps()], ["build", "install", "build_check", "prep"])
        self.assertTrue(any("совпало" in x for x in run.setup))

    def test_build_failures_stop_before_install(self):
        for res, why in (((1, "x\nerror: boom"), "сборка не собралась: error: boom"),
                         ((0, "no path"), "не найден путь APK")):
            self.dev.fail = {"app.sh build": res}
            run = self.runner(build=True)
            self.assertIn(why, agent.build_and_check(run, run.a))
        self.assertEqual(self.dev.count("app.sh install"), 0)

    def test_other_failures(self):
        for key, why in (("app.sh install", "установка не удалась"), ("tree-hash", "хеш дерева"),
                         ("app.sh start", "приложение не запустилось"), ("prep.py", "подготовка:")):
            self.dev.fail = {key: (1, "boom")}
            run = self.runner(apk="/x/a.apk")
            self.assertIn(why, agent.build_and_check(run, run.a), key)

    def test_hash_mismatch_or_absent_blocks_prep(self):
        for got, shown in (("fff999", "fff999"), (None, "не найден")):
            self.dev.build_hash = got
            run = self.runner()
            why = agent.build_and_check(run, run.a)
            self.assertIn(shown, why)
            self.assertIn("НЕ совпало", why)
        self.assertEqual(self.dev.count("prep.py"), 0)
        self.assertEqual(self.dev.count("app.sh install"), 0)


class Report(Base):
    def test_table_setup_video_and_evidence(self):
        run = self.runner()
        run.step("ui", {"action": "tap"}, 0, "l1\nl2\nl3\nl4")
        (self.tmp / "video").mkdir()
        (self.tmp / "video" / "1_0.mp4").write_bytes(b"")
        a = args(setup=["build ok"], eye="e", eye2="e")
        rows = [{"id": "1", "ep": "1", "name": "list", "result": "pass", "check": "ok", "note": "a|b",
                 "evidence": ["1.1", "9.9"]}]
        agent.report(self.tmp, "Demo", a, rows, run.steps)
        text = (self.tmp / "report.md").read_text()
        self.assertIn("| 1 list | pass | ok | - | - | a/b |", text)
        self.assertIn("- build ok", text)
        self.assertIn("[video/1_0.mp4](video/1_0.mp4)", text)
        self.assertIn("1 / шаг 1.1 `ui {\"action\": \"tap\"}`: l1 / l2 / l3", text)
        self.assertNotIn("l4", text)
        self.assertNotIn("9.9", text)
        self.assertIn("глаза look `e`,", text)


class Main(Base):
    TASK = """# Demo

## Пункт 1: log
Check.
Сверка: в логе «done»
"""

    def main(self, model, task=None, extra=()):
        path = self.tmp / "t.md"
        path.write_text(task or self.TASK)
        runs = self.tmp / "runs"
        dev, out = self.dev, io.StringIO()
        argv = ["agent.py", "--task", str(path), "--no-audit", *extra]
        self.code = None
        with mock.patch.object(sys, "argv", argv), mock.patch.object(config.load(), "runs_dir", str(runs)), \
                mock.patch.object(agent.Runner, "sh", lambda s, a, timeout=180: dev(a, timeout)), \
                mock.patch.object(agent, "chat", model), mock.patch.object(agent.signal, "signal"), \
                mock.patch.object(verify, "OCR_BIN", self.tmp / "no-ocr"), contextlib.redirect_stdout(out):
            try:
                agent.main()
            except SystemExit as e:
                self.code = str(e.code)
        self.out = out.getvalue()
        self.run_dir = next(runs.iterdir())
        p = self.run_dir / "verdicts.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def passing(self):
        return Model(says(TAP), says(verdict()))

    def test_confirmed_item_runs_once(self):
        def model(*a, **k):
            msgs = a[1]
            return says(TAP) if len(msgs) == 2 else says(verdict(evidence=[f"{self.ep()}.2"]))

        rows = self.main(model)
        self.assertEqual([r["ep"] for r in rows], ["1"])
        self.assertIn("итог принято", self.out)
        self.assertTrue((self.run_dir / "report.md").is_file())
        self.assertTrue((self.run_dir / "verify.md").is_file())
        self.assertEqual(self.dev.count("session.sh down"), 1)
        self.assertIn("prep.py --restore", self.dev.calls[-2])

    def ep(self):
        marks = [c for c in self.dev.calls if c.startswith("log.sh mark ep")]
        return marks[-1].split("mark ep")[1]

    def failing(self, model_result="fail"):
        def model(m, msgs, *a, **k):
            return says(TAP) if len(msgs) == 2 else says(verdict(model_result, [f"{self.ep()}.2"]))
        self.dev.log_text = "с метки ep1\nnothing"
        return model

    def test_failure_repeats_until_defect(self):
        rows = self.main(self.failing())
        self.assertEqual([(r["ep"], r["attempt"]) for r in rows], [("1", 1), ("1-2", 2)])
        self.assertIn("итог: дефект: 1", self.out)

    def test_repeat_runs_exactly_n_times(self):
        rows = self.main(self.failing(), extra=["--repeat", "4", "--keep-session"])
        self.assertEqual([r["ep"] for r in rows], ["1", "1-2", "1-3", "1-4"])
        self.assertEqual(self.dev.count("session.sh down"), 0)

    def test_retries_limit_for_unresolved(self):
        rows = self.main(Model(says(content="hmm")), extra=["--max-turns", "1", "--retries", "1"])
        self.assertEqual([r["ep"] for r in rows], ["1", "1-2"])

    def test_skipped_item(self):
        rows = self.main(self.passing(), task="# Demo\n\n## Пункт 1: m\nАгент: не выполняет - manual\n")
        self.assertEqual([(r["result"], r["note"]) for r in rows], [("не выполнено агентом", "manual")])
        self.assertEqual(self.dev.count("log.sh mark"), 0)

    def test_failed_item_prep_takes_no_final_state(self):
        task = "# Demo\n\n## Пункт 1: p\nПодготовка пункта: network off\nCheck.\nСверка: в логе «done»\n"
        self.dev.fail = {"prep.py --item": (1, "prep FAIL")}
        rows = self.main(self.passing(), task=task, extra=["--retries", "0"])
        self.assertEqual(rows[0]["result"], "не выполнено агентом")
        self.assertEqual(self.dev.count("--full"), 0)
        self.assertIn("итог: не выполнено: 1", self.out)

    def test_run_not_started_still_restores_and_closes(self):
        self.dev.build_hash = "fff999"
        rows = self.main(self.passing())
        self.assertEqual(rows, [])
        self.assertIn("прогон не начат", self.code)
        self.assertEqual(self.dev.count("session.sh down"), 1)
        self.assertEqual(self.dev.count("prep.py --restore"), 1)

    def test_session_up_failure(self):
        self.dev.fail = {"session.sh up": (2, "busy")}
        self.main(self.passing())
        self.assertIn("rc=2", self.code)
        self.assertEqual(len(self.dev.calls), 1)


SEARCH = "«аспирин» → «Поиск», поле №1"


def input_item(*lines, **kw):
    inputs = [agent.parse_input("Ввод: " + x) for x in lines]
    return item(inputs=inputs, prep_inputs=[], input_errors=[], **kw)


class InputParse(unittest.TestCase):
    def test_parse_input_forms(self):
        e = agent.parse_input("Ввод: " + SEARCH)
        self.assertEqual((e["value"], e["field"], e["index"], e["expect"], e["mode"], e["operator"]),
                         ("аспирин", "Поиск", 1, None, "ime", False))
        e = agent.parse_input("Ввод: «x» → «F», способ: клавиши, ожидается «Y», поле №2")
        self.assertEqual((e["index"], e["expect"], e["mode"]), (2, "Y", "keys"))
        e = agent.parse_input("Ввод: от оператора «Код из SMS» → «Код»")
        self.assertEqual((e["operator"], e["value"], e["prompt"]), (True, None, "Код из SMS"))
        self.assertEqual(agent.parse_input("Ввод: «a» → «F», ожидается «»")["expect"], "")   # пустое ожидание - тоже утверждение
        for bad in ("Ввод: аспирин в поиск", "Ввод: «» → «F»", "Ввод: «a» → «F», что-то", "Ввод: «a» → «F», поле №x"):
            self.assertIsNone(agent.parse_input(bad), bad)

    def test_parse_task_collects_inputs_keeps_body_and_flags_errors(self):
        path = helpers.tmpdir() / "t.md"
        path.write_text("""# Demo

## Пункт 1: поиск
Подготовка пункта: ui fill «слово» → «Поиск», поле №1; ui fill от оператора «c» → «Код»
Введи слово.
Ввод: «аспирин» → «Поиск», поле №1
Ввод: аспирин в поиск
""")
        it = agent.parse_task(path)[2][0]
        self.assertEqual([e["key"] for e in it["inputs"]], [SEARCH])
        self.assertIn("Ввод: " + SEARCH, it["body"])    # модель строки видит
        self.assertEqual([e["value"] for e in it["prep_inputs"]], ["слово"])
        self.assertEqual(it["input_errors"], ["Ввод: аспирин в поиск", "ui fill от оператора «c» → «Код»"])

    def test_fill_tool_only_with_entries_and_values_are_enum(self):
        self.assertNotIn("fill", [t["name"] for t in agent.tools_for(item())])
        tools = {t["name"]: t for t in agent.tools_for(input_item(SEARCH))}
        self.assertEqual(tools["fill"]["parameters"]["properties"]["entry"]["enum"], [SEARCH])
        self.assertNotIn("enum", next(t for t in agent.TOOLS if t["name"] == "fill")["parameters"]["properties"]["entry"])
        self.assertIn("BACK не нажимай", tools["fill"]["description"])


class InputFlow(Base):
    def test_fill_step_records_actual_value_and_runs_ui_fill(self):
        it = input_item(SEARCH)
        v, _, model = self.episode(says(call("fill", entry=SEARCH)), says(verdict(evidence=["1.2"])), it=it)
        step = next(s for s in self.steps() if s["tool"] == "fill")
        self.assertEqual(step["args"], {"entry": SEARCH, "field": "Поиск", "value": "аспирин", "by": "модель"})
        self.assertEqual((step["rc"], step["fill"]["status"], step["fill"]["actual"]), (0, "ok", "аспирин"))
        self.assertIn("значение в поле: «аспирин»", model.texts()[-1])
        line = next(c for c in self.dev.calls if "ui.py fill" in c)
        for part in ("--field=Поиск", "--value=аспирин", "--mode=ime", "--index=1"):
            self.assertIn(part, line)
        self.assertNotIn("--expect", line)
        self.assertEqual(self.dev.count("log.sh mark ui1_1"), 0)   # переходы читает verify только из шагов ui
        self.assertEqual(v["check"], "ok")                          # fill - действие на экране, вердикт без «ни одного действия» не сомнителен

    def test_entry_outside_the_item_is_refused_without_touching_device(self):
        v, _, _ = self.episode(says(call("fill", entry="«секрет» → «Пароль»")), says(verdict("blocked", ["1.1"])), it=input_item(SEARCH))
        step = self.steps()[1]
        self.assertEqual((step["tool"], step["rc"]), ("fill", 2))
        self.assertIn("разрешены только записи пункта", step["out"])
        self.assertEqual(self.dev.count("ui.py fill"), 0)

    def test_mismatch_makes_verdict_doubtful(self):
        self.dev.fill_result = (1, "fill 'Поиск': НЕ совпало\nFILL " + json.dumps({"status": "mismatch", "actual": "x", "asserted": True}))
        v, _, _ = self.episode(says(call("fill", entry=SEARCH)), says(verdict("pass", ["1.2"])), it=input_item(SEARCH))
        self.assertTrue(v["check"].startswith("сомнительно"), v["check"])

    def test_expect_and_keys_mode_are_passed_through(self):
        it = input_item("«9991234567» → «Телефон», ожидается «+7 (999) 123-45-67», способ: клавиши")
        self.episode(says(call("fill", entry=it["inputs"][0]["key"])), says(verdict()), it=it)
        line = next(c for c in self.dev.calls if "ui.py fill" in c)
        self.assertIn("--expect=+7 (999) 123-45-67", line)
        self.assertIn("--mode=keys", line)
        self.assertNotIn("--index", line)

    def test_operator_value_is_asked_after_model_requests_it(self):
        key = "от оператора «Код из SMS» → «Код»"
        (self.tmp / "operator").mkdir()
        (self.tmp / "operator" / "1_2.answer").write_text("123456\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.episode(says(call("fill", entry=key)), says(verdict()), it=input_item(key))
        self.assertIn("ЖДУ ОПЕРАТОРА [1_2]: Код из SMS", out.getvalue())
        line = next(c for c in self.dev.calls if "ui.py fill" in c)
        self.assertIn("--value=123456", line)
        self.assertIn("--operator", line)
        step = next(s for s in self.steps() if s["tool"] == "fill")
        self.assertEqual((step["args"]["source"], step["args"]["by"]), ("оператор", "модель"))
        request = json.loads((self.tmp / "operator" / "1_2.request.json").read_text())
        self.assertEqual((request["prompt"], request["field"]), ("Код из SMS", "Код"))
        self.assertFalse((self.tmp / "operator" / "1_2.answer").exists())   # одноразовый ответ не остаётся

    def test_operator_silence_ends_episode_without_retries(self):
        key = "от оператора «Код из SMS» → «Код»"
        with contextlib.redirect_stdout(io.StringIO()):
            v, usage, _ = self.episode(says(call("fill", entry=key)), says(verdict()), it=input_item(key), operator_timeout=3)
        self.assertEqual((v["result"], v["check"], v["no_retry"]), ("не выполнено агентом", "обвязка", True))
        self.assertEqual(usage["turns"], 1)
        self.assertEqual(self.dev.count("ui.py fill"), 0)
        self.assertEqual([s["rc"] for s in self.steps() if s["tool"] == "fill"], [3])

    def test_prep_fill_runs_before_model_by_harness(self):
        run = self.runner()
        ok, text, sids = run.item_prep(["ui fill «аспирин» → «Поиск», поле №1"])
        self.assertTrue(ok, text)
        step = self.steps()[0]
        self.assertEqual((step["tool"], step["args"]["by"]), ("fill", "обвязка"))
        self.dev.fill_result = (1, "fill: НЕ совпало\nFILL {}")
        ok, text, _ = self.runner().item_prep(["ui fill «аспирин» → «Поиск»"])
        self.assertFalse(ok)
        ok, text, _ = self.runner().item_prep(["ui fill от оператора «c» → «Код»"])
        self.assertEqual((ok, "не разобрано" in text), (False, True))


class Preflight(Base):
    def run_preflight(self, items, operator=False):
        return agent.preflight(self.runner(), items, operator)

    def test_non_ascii_without_adbkeyboard_is_blocked_before_episodes(self):
        self.dev.ime = "com.google.latin/.Ime"
        blocked = self.run_preflight([input_item(SEARCH, id="1"), input_item("«aspirin» → «Поиск»", id="2")])
        self.assertEqual([it["id"] for it, _ in blocked], ["1"])
        self.assertIn("ADBKeyBoard не выбрана", blocked[0][1])
        self.assertIn("com.google.latin/.Ime", blocked[0][1])

    def test_ime_is_asked_once_and_only_when_needed(self):
        self.run_preflight([input_item("«aspirin» → «Поиск»"), item()])
        self.assertEqual(self.dev.count("default_input_method"), 0)
        self.assertEqual(self.run_preflight([input_item(SEARCH, id="1"), input_item(SEARCH, id="2")]), [])
        self.assertEqual(self.dev.count("default_input_method"), 1)

    def test_operator_needs_flag_keys_need_ascii_and_bad_lines_are_reported(self):
        op = input_item("от оператора «Код» → «Код»", id="1")
        self.assertIn("--operator", self.run_preflight([op])[0][1])
        self.assertEqual(self.run_preflight([op], operator=True), [])
        keys = input_item("«привет» → «Код», способ: клавиши", id="2")
        self.assertIn("только ASCII", self.run_preflight([keys])[0][1])
        bad = item(id="3", inputs=[], prep_inputs=[], input_errors=["Ввод: что-то"])
        self.assertIn("не разобрана строка ввода", self.run_preflight([bad])[0][1])
        self.assertEqual(self.run_preflight([item(id="4", skip="manual", inputs=[], prep_inputs=[], input_errors=["x"])]), [])


class ThreadFailures(Base):
    def test_snapshot_survives_failed_dump_thread_and_says_so(self):
        run = self.runner()
        real = self.dev

        def sh(args, timeout=180):
            if "ui.py dump --json" in " ".join(map(str, args)):
                raise OSError("adb пропал")
            return real(args, timeout)

        run.sh = sh
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc, text = run.snapshot("final")
        self.assertEqual(rc, 0)    # снимок есть; нет только дерева
        self.assertIn("дерево UI снимка final1 не снято: adb пропал", out.getvalue())
        self.assertEqual(list(self.tmp.glob(".*.ui.json")), [])


class SpeedUps(Base):
    def test_restore_skipped_until_something_changed_the_device(self):
        run = self.runner()
        run.restore()
        self.assertEqual(self.dev.count("prep.py --restore"), 1)    # первый эпизод: состояние неизвестно
        run.restore()
        self.assertEqual(self.dev.count("prep.py --restore"), 1)    # ничего не менялось - пустой запуск не нужен
        run.item_prep(["ui tap «Open»"])
        run.restore()
        self.assertEqual(self.dev.count("prep.py --restore"), 1)    # ui-шаги состояния не меняют
        run.item_prep(["network off"])
        run.restore()
        self.assertEqual(self.dev.count("prep.py --restore"), 2)
        run.restore(force=True)
        self.assertEqual(self.dev.count("prep.py --restore"), 3)

    def test_plugin_action_and_failed_restore_keep_restore_pending(self):
        with mock.patch.dict(REG.actions, clear=True):
            REG.action("probe", {"name": "probe"}, lambda r, a: (0, "ok"), acts=True)
            run = self.runner()
            run.restore()
            run.call("probe", {})
            run.restore()
        self.assertEqual(self.dev.count("prep.py --restore"), 2)
        self.dev.fail = {"--restore": (1, "boom")}
        run = self.runner()
        with contextlib.redirect_stdout(io.StringIO()):
            run.restore()
            run.restore()
        self.assertEqual(self.dev.count("prep.py --restore"), 4)    # сбой возврата - повторить в следующий раз

    def test_snapshot_pairs_picture_and_tree_without_leftovers(self):
        run = self.runner()
        rc, out = run.snapshot("final")
        png = Path(re.search(r"(/\S+\.png)", out).group(1))
        self.assertEqual(rc, 0)
        self.assertIn('"label"', png.with_name(png.stem + ".ui.json").read_text())
        self.assertEqual(self.dev.count("ui.py dump --json"), 1)
        self.assertEqual(list(self.tmp.glob(".*.ui.json")), [])
        self.dev.fail = {"screen.sh": (0, "no picture")}
        self.assertEqual(self.runner().snapshot("final")[0], 1)
        self.assertEqual(list(self.tmp.glob(".*.ui.json")), [])


class DirectiveTask(unittest.TestCase):
    """Директивы бюджетов в задании: разбор, наследование из «## Общее», синонимы ключей, ветви Flow, ошибки."""

    def setUp(self):
        self.path = helpers.tmpdir() / "t.md"
        self.path.write_text("""# Demo

## Общее
Shared notes.
Budget: feedback <= 1s on exceed: capture, fail
Budget: request PUT /api/v2/cart <= 3s on exceed: capture
Retries: 0

## Пункт 1: slow write
Setup: network off
Input: «aspirin» → «Поиск»
Open it. Budget: not a directive here.
Budget: request PUT /api/v2/cart <= 25s on exceed: flow slow
Retries: 2
Check: на экране «A»

## Пункт 2: plain
Just look.

## Пункт 3: broken
Budget: request PUT /api/v2/cart <= 5s on exceed: flow nowhere
Budget: feedback < 1s

## Flow slow
Capture: shot, log
Expect: на экране «B»
""")

    def items(self):
        return {i["id"]: i for i in agent.parse_task(self.path)[2]}

    def test_directive_lines_hidden_from_model_and_common(self):
        title, common, items = agent.parse_task(self.path)
        self.assertEqual(common, "Shared notes.")
        for it in items:
            self.assertNotIn("Budget:", it["body"].replace("Budget: not a directive here.", ""))
            self.assertNotIn("Retries", it["body"])

    def test_item_inherits_common_and_replaces_by_key(self):
        one, two = self.items()["1"], self.items()["2"]
        self.assertEqual(one["directives"]["budgets"]["request PUT /api/v2/cart"]["limit"], 25.0)
        self.assertEqual(one["directives"]["budgets"]["feedback"]["limit"], 1.0)
        self.assertEqual(two["directives"]["budgets"]["request PUT /api/v2/cart"]["limit"], 3.0)
        self.assertEqual((one["directives"]["retries"], two["directives"]["retries"]), (2, 0))

    def test_aliases_work_like_russian_keys(self):
        one = self.items()["1"]
        self.assertEqual(one["prep"], ["network off"])
        self.assertEqual([e["key"] for e in one["inputs"]], ["«aspirin» → «Поиск»"])
        self.assertNotIn("Check:", one["body"])

    def test_flows_are_not_items(self):
        _, _, items = agent.parse_task(self.path)
        self.assertEqual([i["id"] for i in items], ["1", "2", "3"])
        self.assertEqual(self.items()["1"]["flows"]["slow"], {"capture": ["shot", "log"], "expect": ["на экране «B»"], "errors": []})

    def test_errors_per_item(self):
        items = self.items()
        self.assertEqual(items["1"]["directive_errors"], [])
        self.assertEqual(len(items["3"]["directive_errors"]), 2, items["3"]["directive_errors"])

    def test_dry_run_lists_budgets_and_errors(self):
        r = subprocess.run([sys.executable, str(Path(agent.__file__)), "--task", str(self.path), "--dry"], capture_output=True,
                           text=True, timeout=60, env=dict(os.environ, CHECK_APP_DIR=str(ADAPTER)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("бюджеты: ['feedback', 'request PUT /api/v2/cart']", r.stdout)
        self.assertIn("ОШИБКИ директив", r.stdout)


class BudgetInRun(Base):
    def test_directive_errors_block_item_before_episodes(self):
        bad = item(id="3", inputs=[], prep_inputs=[], input_errors=[], directive_errors=["Budget: не разобрано 'x'"])
        blocked = agent.preflight(self.runner(), [bad, item(id="4", inputs=[], prep_inputs=[], input_errors=[], directive_errors=[])], False)
        self.assertEqual([it["id"] for it, _ in blocked], ["3"])
        self.assertIn("директивы задания", blocked[0][1])

    def test_directives_and_evidence_dir_go_to_prep_environment(self):
        run = self.runner()
        dirs = {"budgets": {"settle": {"key": "settle", "limit": 3.0}}, "abort": 40.0}
        self.episode(says(verdict()), it=item(prep=["network off"], directives=dirs), run=run)
        self.assertEqual(json.loads(run.env["TAPVERDICT_DIRECTIVES"]), dirs)
        self.assertEqual(run.env["TAPVERDICT_EVIDENCE"], str(self.tmp / "evidence"))

    def test_anomaly_in_prep_marks_outcome_without_model(self):
        self.dev.fail = {"prep.py --item": (1, "cart\nprep FAIL: anomaly: запись корзины: за 30.0 с")}
        v, usage, _ = self.episode(says(verdict()), it=item(prep=["cart asc=1"]))
        self.assertEqual((v["result"], v["outcome"], usage["turns"]), ("не выполнено агентом", "anomaly", 0))

    def test_ordinary_prep_failure_is_not_anomaly(self):
        self.dev.fail = {"prep.py --item": (1, "prep FAIL: нет вкладки")}
        v, _, _ = self.episode(says(verdict()), it=item(prep=["cart asc=1"]))
        self.assertNotIn("outcome", v)

    def test_anomaly_flag_resets_between_episodes(self):
        run = self.runner()
        self.dev.fail = {"prep.py --item": (1, "prep FAIL: anomaly: x")}
        self.episode(says(verdict()), it=item(prep=["cart asc=1"]), run=run)
        self.dev.fail = {"prep.py --item": (1, "prep FAIL: other")}
        v, _, _ = self.episode(says(verdict()), it=item(prep=["cart asc=1"]), run=run)
        self.assertNotIn("outcome", v)

    def test_final_state_takes_log_for_budgets_without_conditions(self):
        run = self.runner()
        run.final_state([])
        self.assertEqual(self.dev.count("log.sh since ep1 --all --full"), 0)
        run.final_state([], log=True)
        self.assertEqual(self.dev.count("log.sh since ep1 --all --full"), 1)
        self.assertEqual([s["tool"] for s in self.steps()], ["final_log"])
        self.assertTrue((self.tmp / "shots" / "1_final.log").is_file())


if __name__ == "__main__":
    unittest.main()
