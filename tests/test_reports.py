#!/usr/bin/env python3
"""stats.py, audit.py, regress.py, replay.py, video.py. Модель и adb - заглушки, данные синтетические."""
import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

PLUGINS = '''
def register(api):
    def verify(ep, idx, run, cache, opts):
        st = ep[idx]["args"].get("st") or (opts or {}).get("st", "ok")
        return st, "проба " + st, "отметка"
    api.action("probe", {"name": "probe"}, lambda runner, args: (0, ""), verify=verify)
'''
ADAPTER = helpers.make_adapter(plugins=PLUGINS, stats_no_sub=["mytool"])

from tapverdict import audit, config, plugins, regress, verify, video  # noqa: E402

CFG = config.load()
plugins.load()
RUNS = Path(CFG.runs_dir)
STATS = helpers.ROOT / "tapverdict" / "stats.py"


def task_text(*items):
    out = "# Задание\n\n## Общее\nОбщие заметки.\n"
    for iid, name, clauses in items:
        out += f"\n## Пункт {iid}: {name}\nСделать шаг {iid}.\n" + (f"Сверка: {clauses}\n" if clauses else "")
    return out


def step(sid, tool="probe", args=None, **extra):
    return {"step": sid, "tool": tool, "args": args or {}, "rc": 0, "out": f"вывод {sid}", **extra}


def write_run(name, steps, verdicts):
    run = RUNS / name
    run.mkdir(exist_ok=True)
    (run / "steps.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps))
    (run / "verdicts.jsonl").write_text("".join(json.dumps(v, ensure_ascii=False) + "\n" for v in verdicts))
    return run


def call_main(module, *argv):
    """(код выхода, вывод) main() модуля."""
    buf, code = io.StringIO(), 0
    with mock.patch.object(sys, "argv", [module.__name__, *argv]), contextlib.redirect_stdout(buf):
        try:
            module.main()
        except SystemExit as e:
            code = e.code
    return code, buf.getvalue()


class Stats(unittest.TestCase):
    def setUp(self):
        self.db = Path(CFG.stats_file)
        self.art = helpers.tmpdir()
        for p in (self.db,):
            if p.exists():
                p.unlink()
        self.addCleanup(lambda: self.db.exists() and self.db.unlink())

    def stats(self, *args, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith("EMU_") and k not in ("ART", "OWNER")}
        base.update(CHECK_APP_DIR=str(ADAPTER), ART=str(self.art), **env)
        return subprocess.run([sys.executable, str(STATS), *args], capture_output=True, text=True, env=base,
                              timeout=60)

    def rows(self):
        return [json.loads(x) for x in self.db.read_text().splitlines()]

    def add(self, *args, **env):
        r = self.stats("add", *args, **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.rows()[-1]

    def test_add_basic_record(self):
        r = self.add("app_run", "0", "3", "build", "-t", "x.dart", EMU_AGENT="claude", EMU_GOAL="цель",
                     OWNER="0123456789", EMU_RUN="run1", EMU_STEP="2.3")
        self.assertEqual((r["script"], r["sub"], r["args"], r["rc"], r["agent"], r["goal"], r["owner"]),
                         ("app_run", "build", ["-t", "x.dart"], 0, "claude", "цель", "01234567"))
        self.assertEqual((r["run"], r["step"], r["outcome"]), ("run1", "2.3", ""))
        self.assertEqual(self.add("app_run", "0", "1")["agent"], "unset")

    def test_typed_text_is_not_stored(self):
        for args in (["ui", "0", "1", "type", "пароль123"],
                     ["emu_session", "0", "1", "run", "ui.py", "type", "пароль123"]):
            r = self.add(*args)
            self.assertEqual((r["script"], r["sub"], r["args"]), ("ui", "type", ["<скрыто>"]))
        self.assertNotIn("пароль123", self.db.read_text())

    def test_scripts_without_subcommands(self):
        for script in ("screen_state", "mytool"):
            r = self.add(script, "0", "1", "метка", "--shot")
            self.assertEqual((r["sub"], r["args"]), ("", ["метка", "--shot"]))

    def test_failure_takes_own_journal_line(self):
        (self.art / "journal.txt").write_text("10:00:00 app_run: старое\n10:00:01 app_run: ОШИБКА: нет apk\n"
                                              "10:00:02 other: чужое\n")
        self.assertEqual(self.add("app_run", "1", "1")["outcome"], "ОШИБКА: нет apk")
        self.assertEqual(self.add("app_run", "0", "1")["outcome"], "")
        self.assertEqual(self.add("nolines", "1", "1")["outcome"], "(нет строки в журнале)")

    def test_mark_and_mark_run(self):
        first = self.add("probe", "0", "1", EMU_RUN="r1", EMU_STEP="1.1")
        r = self.stats("mark", first["id"], "partial", "не", "всё")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.rows()[-1]["note"], "не всё")
        # уже отмеченное mark-run не трогает
        self.assertIn("отмечено 0", self.stats("mark-run", "r1", "1.1", "probe", "ok").stdout)
        self.assertNotEqual(self.stats("mark", "нет-такой", "ok").returncode, 0)
        self.assertNotEqual(self.stats("mark", first["id"], "плохо").returncode, 0)

    def test_report_and_last(self):
        self.assertIn("записей нет", self.stats("report").stdout)
        a = self.add("app_run", "0", "2", "build", EMU_AGENT="claude")
        self.add("app_run", "1", "4", "build")
        self.stats("mark", a["id"], "wrong", "не тот экран")
        out = self.stats("report").stdout
        line = next(x for x in out.splitlines() if x.startswith("app_run build"))
        self.assertEqual(line.split()[2:5], ["2", "50%", "0/1/0"])
        self.assertIn("agent=unset", out)
        self.assertIn("не тот экран", out)
        only = self.stats("report", "--agent", "claude").stdout
        self.assertNotIn("agent=unset", only)
        last = self.stats("last", "5").stdout.splitlines()
        self.assertTrue(any(x.startswith(a["id"]) and x.endswith("wrong") for x in last), last)

    def test_report_days_filter(self):
        self.db.write_text(json.dumps({"id": "x", "ts": "2000-01-01 00:00:00", "agent": "a", "script": "s", "sub": "",
                                       "rc": 0, "sec": 1, "args": [], "outcome": ""}) + "\n")
        self.assertIn("записей нет", self.stats("report", "--days", "7").stdout)


class Audit(unittest.TestCase):
    TASK = task_text(("1", "первый", ""), ("2", "второй", ""), ("3", "третий", ""), ("4", "четвёртый", "человек: вид"))

    def setUp(self):
        self.task = helpers.tmpdir() / "t.md"
        self.task.write_text(self.TASK)
        steps = [step("1.1", shots=["shots/a.png"], args={"code": "К1"}), step("2.1"),
                 step("4.1", "ui", {"action": "tap", "arg": "x"}, nav=[helpers.nav_line("push", "A", "/")])]
        verdicts = [{"id": i, "result": "pass"} for i in ("1", "2", "4")]
        self.run_dir = write_run(f"audit-{self.id().split('.')[-1]}", steps, verdicts)
        (self.run_dir / "video").mkdir(exist_ok=True)
        (self.run_dir / "video" / "1_0.mp4").write_bytes(b"")

    def audit(self, *extra):
        code, out = call_main(audit, str(self.run_dir), "--task", str(self.task), *extra)
        self.assertEqual(code, 0, out)
        return (self.run_dir / "audit.md").read_text()

    def section(self, md, iid):
        return md.split(f"## Пункт {iid}:", 1)[1].split("\n## ", 1)[0]

    def test_without_model(self):
        with mock.patch.object(audit.urllib.request, "urlopen", side_effect=AssertionError("сеть")):
            md = self.audit("--no-summary")
        self.assertNotIn("Выжимка", md)
        self.assertNotIn("выжимка не получена", md)
        self.assertIn("**Итог: принято: 1, 2; не решено: 4; не выполнено: 3**", md)
        spot = ["1", "2"][zlib.crc32(self.run_dir.name.encode()) % 2]
        self.assertIn(f"Выборочная проверка «принято»: пункт {spot}**", md)
        one = self.section(md, "1")
        self.assertIn('<img src="shots/a.png"', one)
        self.assertIn("1.1 probe К1", one)
        self.assertIn("[video/1_0.mp4](video/1_0.mp4)", one)
        self.assertIn("> Сверка: человек: вид", self.section(md, "4"))
        self.assertNotIn("### Попытка", self.section(md, "3"))
        self.assertTrue((self.run_dir / "verify.md").exists())

    def test_summary_requested_for_spot_and_unresolved_only(self):
        asked = []

        def fake(model, body, steps):
            asked.append(steps[0]["step"].split(".")[0])
            return "пересказ"
        with mock.patch.object(audit, "summarize", fake):
            md = self.audit()
        spot = ["1", "2"][zlib.crc32(self.run_dir.name.encode()) % 2]
        self.assertEqual(sorted(asked), sorted([spot, "4"]))
        self.assertIn("пересказ", md)

    def test_unavailable_model_does_not_break_report(self):
        with mock.patch.object(audit.urllib.request, "urlopen", side_effect=OSError("нет ollama")):
            md = self.audit()
        self.assertIn("_выжимка не получена: нет ollama_", md)

    def test_summary_flags_unknown_step_references(self):
        reply = io.BytesIO(json.dumps({"message": {"content": "- открыл [шаг 1.1]\n- нажал [шаг 7.7]"}}).encode())
        with mock.patch.object(audit.urllib.request, "urlopen", return_value=reply) as stub:
            text = audit.summarize("m", "тело", [step("1.1", nav=["переход"])])
        self.assertIn("которых нет в попытке: 7.7)", text)
        prompt = json.loads(stub.call_args[0][0].data)["messages"][0]["content"]
        self.assertIn("[шаг 1.1] probe {} rc=0: вывод 1.1 nav: ['переход']", prompt)


class Regress(unittest.TestCase):
    def setUp(self):
        self.etalon = Path(CFG.etalon)
        self.task = Path(CFG.default_task)
        self.task.write_text(task_text(("1", "первый", ""), ("2", "второй", "")))
        for md in RUNS.glob("*/verify.md"):
            md.unlink()
        self.addCleanup(lambda: self.etalon.exists() and self.etalon.unlink())
        self.run_dir = write_run("reg", [step("1.1"), step("1-2.1"), step("2.1", args={"st": "wrong"})],
                                 [{"id": "1", "result": "pass"}, {"id": "1", "ep": "1-2", "result": "fail"},
                                  {"id": "2", "result": "pass"}])

    def etalon_data(self):
        return json.loads(self.etalon.read_text())

    def init(self):
        verify.verify_run(self.run_dir, self.task)
        self.assertEqual(call_main(regress, "--init")[0], 0)

    def test_init_reads_verify_md(self):
        self.init()
        self.assertEqual(self.etalon_data(), {"reg": {
            "1": {"final": "принято", "attempts": {"1": "подтверждено", "1-2": "расхождение"}},
            "2": {"final": "не решено", "attempts": {"2": "fail по правилам"}}}})

    def test_init_applies_adapter_fix(self):
        fix = {"final": "дефект", "attempts": {"2": "fail по правилам"}, "why": "разобрано"}
        with mock.patch.dict(regress.REG.regress_fix, {("reg", "2"): fix}):
            self.init()
        self.assertEqual(self.etalon_data()["reg"]["2"], fix)

    def test_no_difference_then_difference_then_accept(self):
        self.init()
        code, out = call_main(regress)
        self.assertEqual(code, 0, out)
        self.assertIn("пунктов с разницей 0", out)
        data = self.etalon_data()
        data["reg"]["1"] = {"final": "дефект", "attempts": {"1": "fail по правилам"}}
        data["reg"]["2"]["final"] = "принято"
        data["reg"]["9"] = {"final": "принято", "attempts": {}}  # пункта нет в задании
        data["gone"] = {"1": {"final": "принято", "attempts": {}}}
        self.etalon.write_text(json.dumps(data))
        before = (self.run_dir / "verify.md").read_text()
        code, out = call_main(regress)
        self.assertEqual(code, 1)
        self.assertIn("reg 1: итог дефект → принято; попытки 1: fail по правилам → подтверждено", out)
        self.assertIn("1: 1.1 проба ok", out)
        self.assertIn("gone: каталога прогона нет", out)
        self.assertIn("пунктов с разницей 2", out)
        self.assertEqual((self.run_dir / "verify.md").read_text(), before)
        self.assertEqual(call_main(regress, "--accept", "reg", "1")[0], 0)
        self.assertEqual(self.etalon_data()["reg"]["1"]["final"], "принято")
        self.assertEqual(self.etalon_data()["reg"]["2"]["final"], "принято")  # не названный пункт не тронут
        call_main(regress, "--accept", "reg")
        self.assertEqual(call_main(regress)[0], 0)

    def test_old_run_options_from_etalon(self):
        self.init()
        data = self.etalon_data()
        data["reg"]["_opts"] = {"st": "weak"}
        self.etalon.write_text(json.dumps(data))
        code, out = call_main(regress)
        self.assertEqual(code, 1)
        self.assertIn("подтверждено → сомнительно", out)

    @unittest.expectedFailure
    def test_accept_uses_same_options_as_check(self):
        # дефект: regress.py, ветка --accept зовёт current(run) без записи эталона - «_opts» не применяются,
        # принятые итоги не совпадают с тем, что считает проверка, и разница остаётся после --accept
        self.init()
        data = self.etalon_data()
        data["reg"]["_opts"] = {"st": "weak"}
        self.etalon.write_text(json.dumps(data))
        call_main(regress, "--accept", "reg")
        self.assertEqual(call_main(regress)[0], 0)

    @unittest.expectedFailure
    def test_pipe_in_item_name_survives_init(self):
        # дефект: verify.write_md не экранирует «|» в названии пункта, regress.parse_md сдвигает колонки
        self.task.write_text(task_text(("1", "поиск | фильтр", "")))
        self.init()
        self.assertEqual(self.etalon_data()["reg"]["1"]["final"], "принято")


REPLAY_DRIVER = '''
import io, json, runpy, sys, urllib.request
script, sink = sys.argv[1], sys.argv[2]
sys.argv = [script] + sys.argv[3:]
def fake(req, timeout=None):
    with open(sink, "a") as f:
        f.write(req.data.decode() + "\\n")
    chunks = [{"message": {"content": "при", "thinking": "дум"}},
              {"message": {"content": "вет", "tool_calls": [{"function": {"name": "screen"}}]}},
              {"message": {}, "done": True, "done_reason": "stop", "eval_count": 5, "total_duration": 2000000000}]
    return io.BytesIO("".join(json.dumps(c) + "\\n" for c in chunks).encode())
urllib.request.urlopen = fake
runpy.run_path(script, run_name="__main__")
'''


class Replay(unittest.TestCase):
    def setUp(self):
        self.dir = helpers.tmpdir()
        self.task = self.dir / "t.md"
        self.task.write_text("# T\n\n## Общее\nОбщие заметки.\n\n## Пункт 5: пятый\nОткрыть.\n"
                             "look: «Виден список?»\nСверка: на экране «секрет»\n")
        steps = [step("5.1", "reset"), step("5-3.1", "reset"), step("5-3.2", "ui", {"by": "обвязка"}),
                 step("5-3.3", "screen"), step("5-3.4", "final", {"by": "обвязка"})]
        (self.dir / "steps.jsonl").write_text("".join(json.dumps(s) + "\n" for s in steps))

    def replay(self, *args):
        sink = self.dir / "requests.jsonl"
        r = subprocess.run([sys.executable, "-c", REPLAY_DRIVER, str(helpers.ROOT / "tapverdict" / "replay.py"),
                            str(sink), str(self.dir), "5-3", "--task", str(self.task), *args],
                           capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, CHECK_APP_DIR=str(ADAPTER), PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(x) for x in sink.read_text().splitlines()], r.stdout

    def test_request_and_output(self):
        reqs, out = self.replay("--model", "m1", "--n", "2")
        self.assertEqual(len(reqs), 2)
        body = reqs[0]
        user = body["messages"][1]["content"]
        for part in ("Общие заметки.", "Пункт 5: пятый", "вывод 5-3.1", "вывод 5-3.2"):
            self.assertIn(part, user)
        for part in ("секрет", "вывод 5.1", "вывод 5-3.3"):
            self.assertNotIn(part, user)
        self.assertEqual((body["model"], body["think"]), ("m1", False))
        names = [t["function"]["name"] for t in body["tools"]]
        self.assertIn("probe", names)
        look = next(t["function"] for t in body["tools"] if t["function"]["name"] == "look")
        self.assertEqual(look["parameters"]["properties"]["question"]["enum"], ["Виден список?"])
        self.assertIn("#2 m1 think=False: done_reason=stop eval=5 2.0 с | content 6 | thinking 3", out)
        self.assertIn('"screen"', out)

    def test_flags(self):
        reqs, _ = self.replay("--think", "--notools", "--num-predict", "7")
        self.assertNotIn("tools", reqs[0])
        self.assertTrue(reqs[0]["think"])
        self.assertEqual(reqs[0]["options"]["num_predict"], 7)

    @unittest.expectedFailure
    def test_state_after_verdict_is_not_in_first_turn(self):
        # дефект: replay.py берёт все шаги с args.by = «обвязка», а так же помечены final/bottom/final_log,
        # снятые после вердикта: первый ход получает состояние из конца эпизода
        reqs, _ = self.replay()
        self.assertNotIn("вывод 5-3.4", reqs[0]["messages"][1]["content"])


class Video(unittest.TestCase):
    def test_files_of_one_episode_only(self):
        out = helpers.tmpdir()
        self.assertEqual(video.files(out, "5"), [])
        (out / "video").mkdir()
        for n in ("5_1.mp4", "5_0.mp4", "5-2_0.mp4", "15_0.mp4", "5_0.txt", "5_x.mp4"):
            (out / "video" / n).write_bytes(b"")
        self.assertEqual(video.files(out, "5"), ["video/5_0.mp4", "video/5_1.mp4"])
        self.assertEqual(video.files(str(out), "5-2"), ["video/5-2_0.mp4"])

    def test_recorder_stops_pulls_and_cleans(self):
        started, stop, commands = threading.Event(), threading.Event(), []

        def sh(args, timeout):
            command = args[-1]
            commands.append(command)
            if "screenrecord" in command:
                started.set()
                stop.wait(10)
                return 130, ""
            if "pkill" in command:
                stop.set()
            return 0, ""
        out = helpers.tmpdir()
        with video.Recorder(sh, "session.sh", out, "5"):
            self.assertTrue(started.wait(10))
        self.assertTrue((out / "video").is_dir())
        self.assertTrue(any("pull /sdcard/tapverdict_5_0.mp4" in c and "5_0.mp4'" in c for c in commands))
        self.assertTrue(any("rm -f /sdcard/tapverdict_5_0.mp4" in c for c in commands))

    def test_recording_failure_does_not_break_run(self):
        calls = []

        def sh(args, timeout):
            calls.append(args[-1])
            return (1, "нет screenrecord") if "screenrecord" in args[-1] else (0, "")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with video.Recorder(sh, "session.sh", helpers.tmpdir(), "5") as rec:
                rec.thread.join(10)
        self.assertEqual(sum("screenrecord" in c for c in calls), 1)
        self.assertIn("ВНИМАНИЕ: видео 5: rc=1", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
