#!/usr/bin/env python3
"""verify.py: итог попытки, разбор задания, verify_run, плагинные сверки, отметки, OCR. Синтетические данные.

Таблицы check_clauses и item_final - в verify_table.py, здесь не повторяются.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

PLUGINS = '''
def register(api):
    def verify(ep, idx, run, cache, opts):
        args = ep[idx]["args"]
        if "key" in args:
            cache.setdefault(args["key"], "value-" + args["key"])
        st = args.get("st") or (opts or {}).get("st", "ok")
        return st, "проба " + st, "отметка " + st
    api.action("probe", {"name": "probe"}, lambda runner, args: (0, ""), verify=verify)
    api.action("noverify", {"name": "noverify"}, lambda runner, args: (0, ""))
    api.task_options = lambda header: dict(
        line.split("=", 1) for line in header.splitlines() if "=" in line)
    api.cache_keep = lambda value: value != "value-temp"
'''
ADAPTER = helpers.make_adapter(plugins=PLUGINS)

from tapverdict import plugins, verify  # noqa: E402
from tapverdict.plugins import REG, Registry  # noqa: E402

plugins.load()


def nav(action, route, prev):
    return helpers.nav_line(action, route, prev)


def ui(action, arg, *navs, step="1.1"):
    return {"step": step, "tool": "ui", "args": {"action": action, "arg": arg}, "out": "", "rc": 0, "nav": list(navs)}


def probe(st=None, step="1.1", **args):
    if st:
        args["st"] = st
    return {"step": step, "tool": "probe", "args": args, "out": "", "rc": 0}


def numbered(*steps, ep="1"):
    return [{**s, "step": f"{ep}.{i}"} for i, s in enumerate(steps, 1)]


def item(*clauses):
    return {"name": "x", "body": "", "clauses": list(clauses)}


def make_run(steps, verdicts, task_text):
    d = helpers.tmpdir() / "20300101-000000"
    d.mkdir()
    (d / "steps.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps))
    (d / "verdicts.jsonl").write_text("".join(json.dumps(v, ensure_ascii=False) + "\n" for v in verdicts))
    task = d.parent / "task.md"
    task.write_text(task_text)
    return d, task


def task_text(*items, header=""):
    out = f"# Задание\n{header}\n## Общее\nЗаметки.\n"
    for iid, clauses in items:
        out += f"\n## Пункт {iid}: пункт {iid}\nСделать.\n" + (f"Сверка: {clauses}\n" if clauses else "")
    return out


class CleanReg(unittest.TestCase):
    """Каждый тест может менять реестр: после него он восстанавливается."""

    def setUp(self):
        saved = {k: (v.copy() if isinstance(v, (list, dict)) else v) for k, v in vars(REG).items()}
        self.addCleanup(lambda: vars(REG).update(saved))


class AttemptStatus(CleanReg):
    def attempt(self, statuses, agent="pass"):
        ep = numbered(*[probe(s) for s in statuses])
        return verify.verify_attempt(ep, item(), agent, {})

    def test_priority_of_statuses(self):
        for statuses, want in [
                (["ok", "partial", "weak", "other", "wrong"], "fail по правилам"),
                (["ok", "partial", "weak", "other"], "иное поведение"),
                (["ok", "partial", "weak"], "сомнительно"),
                (["ok", "partial"], "частично"),
                (["ok", "ok"], "подтверждено")]:
            for order in (statuses, statuses[::-1]):
                with self.subTest(order=order):
                    self.assertEqual(self.attempt(order)[0], want)

    def test_agent_verdict_only_downgrades_clean_rules(self):
        for agent in ("fail", "blocked"):
            res, notes = self.attempt(["ok"], agent)
            self.assertEqual(res, "расхождение")
            self.assertIn(f"правила ok, агент {agent}", notes)
        self.assertEqual(self.attempt(["wrong"], "pass")[0], "fail по правилам")
        self.assertEqual(self.attempt(["partial"], "fail")[0], "частично")

    def test_not_performed(self):
        for agent in (None, "не выполнено агентом"):
            self.assertEqual(self.attempt(["wrong"], agent), ("не выполнено", []))

    def test_nothing_to_check(self):
        REG.empty_note = "пусто для проверки"
        ep = numbered({"tool": "noverify", "args": {}, "out": ""})
        self.assertEqual(verify.verify_attempt(ep, item(), "pass", {}), ("частично", ["пусто для проверки"]))

    def test_notes_and_marks_carry_step_numbers(self):
        marks = []
        res, notes = verify.verify_attempt(numbered(probe("ok"), probe("weak")), item(), "pass", {}, marks)
        self.assertEqual(res, "сомнительно")
        self.assertEqual(notes, ["1.1 проба ok", "1.2 проба weak"])
        self.assertEqual(marks, [("1.1", "probe", "ok", "отметка ok"), ("1.2", "probe", "weak", "отметка weak")])

    def test_required_checks_and_attempt_start(self):
        REG.required(lambda it, ep: [] if any(s["tool"] == "probe" for s in ep) else [("partial", "нет probe")])
        seen = []
        REG.attempt_start.append(lambda ep, cache: seen.append(len(ep)))
        res, notes = verify.verify_attempt([], item(), "pass", {})
        self.assertEqual((res, notes), ("частично", ["нет probe"]))
        self.assertEqual(verify.verify_attempt(numbered(probe()), item(), "pass", {})[0], "подтверждено")
        self.assertEqual(seen, [0, 1])


class Clauses(CleanReg):
    def test_plugin_clause_gets_match_and_cache(self):
        def clause(ep, m, run, cache):
            cache["seen"] = m.group(1)
            return ("ok" if m.group(1) == "7" else "other"), f"число {m.group(1)}"
        REG.clause(r"число = (\d+)", clause)
        cache = {}
        self.assertEqual(verify.verify_attempt([], item("число = 7"), "pass", cache), ("подтверждено", ["число 7"]))
        self.assertEqual(cache, {"seen": "7"})
        self.assertEqual(verify.verify_attempt([], item("число = 8"), "pass", {})[0], "иное поведение")

    def test_plugin_clause_must_match_whole_condition(self):
        REG.clause(r"число", lambda *a: ("ok", ""))
        self.assertEqual(verify.check_clauses([], ["число и ещё"]),
                         [("partial", "условие не разобрано: число и ещё")])

    def test_human_clause_is_never_better_than_partial(self):
        res, notes = verify.verify_attempt(numbered(probe("ok")), item("человек: плавность перехода"), "pass", {})
        self.assertEqual(res, "частично")
        self.assertIn("к человеку: плавность перехода", notes)

    def test_plugin_look_signal_overrides_eyes(self):
        REG.look_signal("список", lambda step, run: (step.get("sig"), "признак"))
        step = {"tool": "look", "args": {"question": "Виден ли список?"}, "out": "no (глаза)", "sig": "yes"}
        (status, text), = verify.check_clauses(numbered(step), ["look «список» = yes"])
        self.assertEqual(status, "ok")
        self.assertIn("РАСХОЖДЕНИЕ", text)


class SecondPop(CleanReg):
    """Сверщик возвратов берёт из шага только первый pop."""
    OPEN = ui("tap", "Открыть список", nav("push", "ListScreen", "/"))
    CLAUSE = ["возврат BACK → ListScreen"]
    BACK_OK = nav("pop", "ItemScreen", "ListScreen")

    def statuses(self, *steps, clauses=None):
        return [s for s, _ in verify.check_clauses(numbered(*steps), clauses or self.CLAUSE)]

    def test_one_back_closing_two_screens_is_not_ok(self):
        # дефект: один BACK вернул на ListScreen и тут же закрыл и его (приложение уже на «/»).
        # verify.py check_clauses: `pops[0]` - остальные pop шага отбрасываются, итог ["ok"].
        got = self.statuses(self.OPEN, ui("key", "BACK", self.BACK_OK, nav("pop", "ListScreen", "/")))
        self.assertNotEqual(got, ["ok"])

    def test_one_back_closing_extra_sheet_after_return_is_not_ok(self):
        got = self.statuses(self.OPEN, ui("key", "BACK", self.BACK_OK, nav("pop", "ModalBottomSheetRoute<void>", "/")))
        self.assertNotEqual(got, ["ok"])

    def test_order_of_pops_in_one_step_decides(self):
        # те же два pop, но шторка первой: сверяется только она
        sheet = nav("pop", "ModalBottomSheetRoute<void>", "ItemScreen")
        self.assertEqual(self.statuses(self.OPEN, ui("key", "BACK", sheet, self.BACK_OK)), ["partial", "wrong"])

    def test_extra_pop_by_second_back_is_reported(self):
        got = self.statuses(self.OPEN, ui("key", "BACK", self.BACK_OK),
                            ui("key", "BACK", nav("pop", "ListScreen", "/")))
        self.assertEqual(sorted(got), ["ok", "partial"])

    def test_pop_by_other_tap_after_return_is_ignored(self):
        # по шапке verify.py возврат - только BACK/«Назад»; закрытие другим нажатием не учитывается
        got = self.statuses(self.OPEN, ui("key", "BACK", self.BACK_OK),
                            ui("tap", "Закрыть", nav("pop", "ListScreen", "/")))
        self.assertEqual(got, ["ok"])


class ParseTask(unittest.TestCase):
    def test_items_clauses_and_ids(self):
        path = helpers.tmpdir() / "t.md"
        path.write_text("# T\n\n## Общее\nСверка: не пункт\n\n## Пункт 1: первый \n"
                        "Текст.\nСверка: возврат BACK → / ;  на экране «A»;\n\n"
                        "## Пункт 5a: второй\nУпоминание Сверка: в середине строки.\n## Прочее\nx\n")
        items = verify.parse_task(path)
        self.assertEqual(list(items), ["1", "5a"])
        self.assertEqual(items["1"]["name"], "первый")
        self.assertEqual(items["1"]["clauses"], ["возврат BACK → /", "на экране «A»"])
        self.assertEqual(items["5a"]["clauses"], [])

    def test_needs_flags(self):
        self.assertTrue(verify.needs_screen(["порядок «A» → «B»"]))
        self.assertFalse(verify.needs_screen(["в логе «A»"]))
        self.assertTrue(verify.needs_log(["нет в логе «A» после «B»"]))
        self.assertTrue(verify.needs_bottom(["внизу «A»"]))
        self.assertFalse(verify.needs_bottom(["на экране «A»"]))


class VerifyRun(CleanReg):
    def test_attempts_items_and_report(self):
        steps = numbered(probe("wrong"), ep="1") + numbered(probe("ok"), ep="1-2") + numbered(probe("ok"), ep="2")
        verdicts = [{"id": "1", "ep": "1", "result": "pass"}, {"id": "1", "ep": "1-2", "result": "pass"},
                    {"id": "2", "result": "fail"}]
        run, task = make_run(steps, verdicts, task_text(("1", ""), ("2", "человек: a|b"), ("3", "")))
        res = verify.verify_run(run, task)
        self.assertEqual([(a[0], a[2]) for a in res["1"]["attempts"]],
                         [("1", "fail по правилам"), ("1-2", "подтверждено")])
        self.assertEqual(res["1"]["final"], "не решено")
        self.assertEqual(res["2"]["attempts"][0][:3], ("2", "fail", "частично"))
        self.assertEqual(res["3"], {"name": "пункт 3", "final": "не выполнено",
                                    "attempts": [("3", "-", "не выполнено", [])]})
        md = (run / "verify.md").read_text()
        self.assertIn("**Итог: не решено: 1, 2; не выполнено: 3**", md)
        self.assertIn("к человеку: a/b", md)  # «|» не ломает таблицу

    def test_write_false_leaves_no_report(self):
        run, task = make_run([], [], task_text(("1", "")))
        verify.verify_run(run, task, write=False)
        self.assertFalse((run / "verify.md").exists())

    def test_opts_from_header_and_override(self):
        run, task = make_run(numbered(probe()), [{"id": "1", "result": "pass"}],
                             task_text(("1", ""), header="st=weak"))
        self.assertEqual(verify.verify_run(run, task)["1"]["attempts"][0][2], "сомнительно")
        res = verify.verify_run(run, task, opts={"st": "wrong"})
        self.assertEqual(res["1"]["attempts"][0][2], "fail по правилам")

    def test_cache_keeps_only_wanted_values_and_is_reused(self):
        run, task = make_run(numbered(probe(key="a"), probe(key="temp")), [{"id": "1", "result": "pass"}],
                             task_text(("1", "")))
        verify.verify_run(run, task)
        path = run / "cache.json"
        self.assertEqual(json.loads(path.read_text()), {"a": "value-a"})
        path.write_text(json.dumps({"a": "прежнее"}))
        verify.verify_run(run, task)
        self.assertEqual(json.loads(path.read_text()), {"a": "прежнее"})

    def test_cache_never_loses_keys(self):
        run, _ = make_run([], [], task_text())
        (run / "cache.json").write_text('{"old": "value-temp"}')
        before = verify.load_cache(run)
        verify.save_cache(run, {**before, "new": "n"}, before)
        self.assertEqual(verify.load_cache(run), {"old": "value-temp"})

    def test_broken_cache_is_empty(self):
        run, _ = make_run([], [], task_text())
        (run / "cache.json").write_text("{")
        self.assertEqual(verify.load_cache(run), {})

    def test_summary_line_order(self):
        res = {str(i): {"final": f} for i, f in enumerate(
            ["не выполнено", "не решено", "дефект", "принято", "поведение не из задания", "принято"])}
        self.assertEqual(verify.summary_line(res), "принято: 3, 5; дефект: 2; поведение не из задания: 4; "
                                                   "не решено: 1; не выполнено: 0")

    def test_command_line(self):
        run, task = make_run(numbered(probe()), [{"id": "1", "result": "pass"}], task_text(("1", "")))
        r = subprocess.run([sys.executable, verify.__file__, str(run), "--task", str(task)], capture_output=True,
                           text=True, timeout=60, env=dict(os.environ, CHECK_APP_DIR=str(ADAPTER)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1: принято (1=подтверждено)", r.stdout)
        self.assertIn("итог: принято: 1", r.stdout)


class MarkRun(CleanReg):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"CHECK_APP_DIR": str(ADAPTER)})
        env.start()
        self.addCleanup(env.stop)
        self.db = ADAPTER / "stats.jsonl"
        self.addCleanup(lambda: self.db.exists() and self.db.unlink())

    def records(self, run, *steps):
        self.db.write_text("".join(json.dumps(
            {"id": f"r{s}", "ts": "2030-01-01 00:00:00", "run": run.name, "step": s, "script": "probe"}) + "\n"
            for s in steps))

    def marks(self):
        rows = [json.loads(x) for x in self.db.read_text().splitlines()]
        return {r["id"]: r["verdict"] for r in rows if r.get("kind") == "mark"}

    def test_ok_and_weak_are_marked_others_left_to_human(self):
        steps = numbered(probe("ok"), probe("weak"), probe("partial"), probe("wrong"), probe("other"))
        run, task = make_run(steps, [{"id": "1", "result": "pass"}], task_text(("1", "")))
        self.records(run, "1.1", "1.2", "1.3", "1.4", "1.5")
        msg = verify.mark_run(run, task)
        self.assertEqual(self.marks(), {"r1.1": "ok", "r1.2": "wrong"})
        self.assertIn("отмечено ok 1, wrong 1; шагов probe 5", msg)

    def test_skips_unperformed_and_unknown_items(self):
        run, task = make_run(numbered(probe()), [{"id": "1", "result": "не выполнено агентом"},
                                                 {"id": "9", "result": "pass"}], task_text(("1", "")))
        self.records(run, "1.1")
        msg = verify.mark_run(run, task)
        self.assertEqual(self.marks(), {})
        self.assertIn("в базе нет записей с этим прогоном", msg)


class Ocr(unittest.TestCase):
    def setUp(self):
        self.run_dir = helpers.tmpdir()
        (self.run_dir / "s.png").write_bytes(b"")
        self.step = {"tool": "final", "shots": ["s.png"]}
        self.cache = self.run_dir / "s.ocr.txt"

    def ocr(self, script=None):
        binary = self.run_dir / "fake_ocr"
        if script is not None:
            binary.write_text("#!/bin/sh\n" + script + "\n")
            binary.chmod(0o755)
        with mock.patch.object(verify, "OCR_BIN", binary):
            return verify.shot_ocr(self.run_dir, self.step)

    def test_no_binary_gives_empty_and_no_cache(self):
        self.assertEqual(self.ocr(), "")
        self.assertFalse(self.cache.exists())

    def test_cache_works_without_binary(self):
        self.cache.write_text("из кэша")
        self.assertEqual(self.ocr(), "из кэша")

    def test_binary_output_is_cached(self):
        self.assertEqual(self.ocr("""echo '{"lines": [{"text": "A"}, {"text": "B"}]}'"""), "A\nB")
        self.assertEqual(self.cache.read_text(), "A\nB")

    def test_broken_binary_is_not_cached(self):
        self.assertEqual(self.ocr("echo мусор; exit 1"), "")
        self.assertFalse(self.cache.exists())

    def test_screen_clause_without_binary_and_dump_is_partial(self):
        with mock.patch.object(verify, "OCR_BIN", self.run_dir / "none"):
            got = verify.check_clauses([{**self.step, "step": "1.1"}], ["на экране «A»"], self.run_dir)
        self.assertEqual(got, [("partial", "на экране «A»: снимка экрана нет")])

    def test_slash_in_condition_text_matches_slash_in_node_label(self):
        (self.run_dir / "s.ui.json").write_text(
            json.dumps({"nodes": [{"label": "2 / Корзина", "y0": 10}]}, ensure_ascii=False))
        step = {**self.step, "step": "1.1"}
        with mock.patch.object(verify, "OCR_BIN", self.run_dir / "none"):
            got = verify.check_clauses([step], ["на экране «2 / Корзина»"], self.run_dir)
        self.assertEqual(got[0][0], "ok", got)


class FillClauseTest(unittest.TestCase):
    @staticmethod
    def fill_step(status, field="Поиск", value="аспирин", actual="аспирин", asserted=False, step="1.1"):
        return {"step": step, "tool": "fill", "args": {"entry": "e", "field": field, "value": value, "by": "модель"}, "rc": 0, "out": "",
                "fill": {"status": status, "actual": actual, "expect": value, "asserted": asserted}}

    def check(self, steps, clause):
        return verify.check_clauses(steps, [clause])

    def test_ok_partial_and_selection_by_field_and_value(self):
        self.assertEqual(self.check([self.fill_step("ok")], "введено «аспирин» в «поиск»")[0][0], "ok")
        self.assertEqual(self.check([self.fill_step("ok")], "введено в «Поиск»")[0][0], "ok")
        self.assertEqual(self.check([], "введено «аспирин» в «Поиск»")[0][0], "partial")
        self.assertEqual(self.check([self.fill_step("ok", value="ибупрофен")], "введено «аспирин» в «Поиск»")[0][0], "partial")
        self.assertEqual(self.check([self.fill_step("ok", field="Адрес")], "введено «аспирин» в «Поиск»")[0][0], "partial")

    def test_mismatch_is_wrong_only_when_expectation_was_declared(self):
        got = self.check([self.fill_step("mismatch", actual="x", asserted=True)], "введено «аспирин» в «Поиск»")[0]
        self.assertEqual(got[0], "wrong")
        self.assertIn("ждали", got[1])
        self.assertEqual(self.check([self.fill_step("mismatch", actual="x")], "введено «аспирин» в «Поиск»")[0][0], "weak")

    def test_not_entered_is_weak_and_last_step_decides(self):
        for st in ("empty", "no_field", "forbidden", "no_ime", None):
            self.assertEqual(self.check([self.fill_step(st)], "введено «аспирин» в «Поиск»")[0][0], "weak", st)
        steps = [self.fill_step("empty", step="1.1"), self.fill_step("ok", step="1.2")]
        self.assertEqual(self.check(steps, "введено «аспирин» в «Поиск»")[0][0], "ok")

    def test_item_result_follows_clause(self):
        bad = [self.fill_step("mismatch", actual="x", asserted=True)]
        self.assertEqual(verify.verify_attempt(bad, item("введено «аспирин» в «Поиск»"), "pass", {})[0], "fail по правилам")
        good = [self.fill_step("ok")]
        self.assertEqual(verify.verify_attempt(good, item("введено «аспирин» в «Поиск»"), "pass", {})[0], "подтверждено")


def req_line(t, phase, method="PUT", path="/api/v2/cart", status=None):
    st = status if status is not None else "null"
    return (f"12-09 {t} I/flutter ( 4600): [http-{phase}] | {t[:8]} {t[9:12]}ms | {method} https://x.example{path} "
            f"RequestId: null Status: {st} ErrorType: null")


class BudgetChecks(CleanReg):
    """Бюджеты и ветви Flow в сверке: превышение по логу эпизода и по событиям ожиданий подготовки."""
    TASK = """# Задание

## Общее
Заметки.
Budget: request PUT /api/v2/cart <= 3s on exceed: capture, fail

## Пункт 1: запись
Сделать.
Budget: request PUT /api/v2/cart <= 3s on exceed: {actions}
Check: человек: смотреть

## Flow slow
Expect: человек: проверить ветвь
"""

    def run_item(self, actions="capture, fail", log=None, steps=()):
        run, task = make_run([], [], self.TASK.replace("{actions}", actions))
        item_ = verify.parse_task(task)["1"]
        ep = numbered(probe("ok"), *steps)
        if log is not None:
            (run / "shots").mkdir()
            (run / "shots" / "1_final.log").write_text(log)
            ep.append({"step": "1.9", "tool": "final_log", "args": {}, "out": "", "rc": 0, "log": "shots/1_final.log"})
        return verify.verify_attempt(ep, item_, "pass", {}, run=run)

    def test_parse_task_directives_flows_and_aliases(self):
        run, task = make_run([], [], self.TASK.replace("{actions}", "flow slow"))
        it = verify.parse_task(task)["1"]
        self.assertEqual(it["clauses"], ["человек: смотреть"])
        self.assertNotIn("Budget", it["body"])
        self.assertEqual(it["directives"]["budgets"]["request PUT /api/v2/cart"]["flow"], "slow")
        self.assertEqual(it["flows"]["slow"]["expect"], ["человек: проверить ветвь"])

    def test_exceeded_with_fail_is_wrong(self):
        log = req_line("14:00:00.000", "request") + "\n" + req_line("14:00:04.500", "response", status=200)
        res, notes = self.run_item(log=log)
        self.assertEqual(res, "fail по правилам")
        self.assertTrue(any("превышен" in n and "4.50" in n for n in notes), notes)

    def test_within_budget_does_not_change_result_and_is_noted(self):
        log = req_line("14:00:00.000", "request") + "\n" + req_line("14:00:01.100", "response", status=200)
        res, notes = self.run_item(log=log)
        self.assertEqual(res, "частично")   # «человек:» в пункте; бюджет сам пункт не подтверждает и не заваливает
        self.assertTrue(any("наибольший 1.10" in n for n in notes), notes)

    def test_exceeded_without_fail_is_only_a_note(self):
        log = req_line("14:00:00.000", "request") + "\n" + req_line("14:00:04.500", "response", status=200)
        res, notes = self.run_item("capture", log=log)
        self.assertEqual(res, "частично")
        self.assertTrue(any("превышен" in n for n in notes))

    def test_unanswered_request_is_noted_not_failed(self):
        res, notes = self.run_item(log=req_line("14:00:00.000", "request"))
        self.assertEqual(res, "частично")
        self.assertTrue(any("без ответа" in n for n in notes), notes)

    def test_error_end_counts_as_end(self):
        log = req_line("14:00:00.000", "request") + "\n" + req_line("14:00:00.010", "error", status=500)
        self.assertEqual(self.run_item(log=log)[0], "частично")

    def test_flow_clauses_only_when_branch_taken(self):
        slow = req_line("14:00:00.000", "request") + "\n" + req_line("14:00:25.000", "response", status=200)
        fast = req_line("14:00:00.000", "request") + "\n" + req_line("14:00:01.000", "response", status=200)
        res, notes = self.run_item("flow slow", log=slow)
        self.assertEqual(res, "частично")
        self.assertTrue(any("проверить ветвь" in n for n in notes), notes)
        res, notes = self.run_item("flow slow", log=fast)
        self.assertFalse(any("проверить ветвь" in n for n in notes), notes)

    def test_no_log_with_fail_budget_is_partial_not_pass(self):
        res, notes = self.run_item()
        self.assertEqual(res, "частично")
        self.assertTrue(any("не измерено" in n for n in notes))

    def test_feedback_budget_is_not_measured(self):
        for actions, note_only in (("fail", False), ("capture", True)):
            run, task = make_run([], [], "# T\n\n## Пункт 1: x\nSees.\nBudget: feedback <= 1s on exceed: " + actions + "\n")
            it = verify.parse_task(task)["1"]
            res, notes = verify.verify_attempt(numbered(probe("ok")), it, "pass", {}, run=run)
            self.assertEqual(res, "подтверждено" if note_only else "частично", (actions, notes))
            self.assertTrue(any("не измерено" in n for n in notes))

    def test_prep_wait_event_over_budget(self):
        ev = {"what": "запись корзины", "budget": "settle", "elapsed": 4.2, "exceeded": True, "ok": True,
              "evidence": "evidence/1.2_settle"}
        run, task = make_run([], [], "# T\n\n## Пункт 1: x\nSees.\nBudget: settle <= 3s\n")
        it = verify.parse_task(task)["1"]
        prep = {"step": "1.2", "tool": "prep", "args": {}, "rc": 0, "out": "cart ok\nBUDGET " + json.dumps(ev, ensure_ascii=False)}
        res, notes = verify.verify_attempt(numbered(probe("ok"), prep), it, "pass", {}, run=run)
        self.assertEqual(res, "fail по правилам")
        self.assertTrue(any("evidence/1.2_settle" in n for n in notes), notes)


class AnomalyAndFlaky(CleanReg):
    def verdicts(self, *rows):
        run, task = make_run(numbered(probe("ok"), ep="1") + numbered(probe("ok"), ep="1-2"), list(rows), task_text(("1", "")))
        return verify.verify_run(run, task, write=False)["1"]

    def test_anomaly_attempt_and_item(self):
        r = self.verdicts({"id": "1", "ep": "1", "result": "не выполнено агентом", "outcome": "anomaly", "note": "запись за 30 с"})
        self.assertEqual((r["final"], r["attempts"][0][2]), ("аномалия среды", "аномалия среды"))
        self.assertIn("запись за 30 с", r["attempts"][0][3][0])

    def test_plain_not_performed_stays_not_performed(self):
        r = self.verdicts({"id": "1", "ep": "1", "result": "не выполнено агентом"})
        self.assertEqual(r["final"], "не выполнено")

    def test_pass_on_retry_is_flaky(self):
        r = self.verdicts({"id": "1", "ep": "1", "result": "не выполнено агентом", "outcome": "anomaly", "note": "x"},
                          {"id": "1", "ep": "1-2", "result": "pass"})
        self.assertEqual((r["final"], r.get("flaky")), ("принято", 2))
        self.assertIn("нестабильно: 1 (с попытки 2)", verify.summary_line({"1": r}))

    def test_pass_on_first_attempt_is_not_flaky(self):
        r = self.verdicts({"id": "1", "ep": "1", "result": "pass"})
        self.assertEqual((r["final"], r.get("flaky")), ("принято", None))

    def test_summary_line_has_anomaly(self):
        self.assertEqual(verify.summary_line({"1": {"final": "аномалия среды"}, "2": {"final": "принято"}}),
                         "принято: 2; аномалия среды: 1")


if __name__ == "__main__":
    unittest.main()
