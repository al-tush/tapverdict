"""Бюджеты, ожидание, разбор запросов по логу и набор доказательств (tapverdict/budget.py). Без устройства."""
import json
import unittest

import helpers  # noqa: F401  (путь к ядру)
from helpers import tmpdir
from tapverdict import budget


def line(t, phase, method, path, status=None, rid="null"):
    st = status if status is not None else "null"
    return (f"12-09 {t} I/flutter ( 4600): [http-{phase}] | {t[:8]} {t[9:12]}ms | {method} https://x.example{path} "
            f"RequestId: {rid} Status: {st} ErrorType: null")


class Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s


class Durations(unittest.TestCase):
    def test_units(self):
        self.assertEqual(budget.parse_duration("1s"), 1.0)
        self.assertEqual(budget.parse_duration("500ms"), 0.5)
        self.assertEqual(budget.parse_duration("2.5s"), 2.5)

    def test_bad(self):
        for bad in ("1", "s", "1 s", "1m", "-1s", ""):
            with self.assertRaises(ValueError, msg=bad):
                budget.parse_duration(bad)


class Directives(unittest.TestCase):
    def parse(self, text):
        rest, d = budget.split_text(text)
        return rest, d

    def test_budget_forms(self):
        _, d = self.parse("Budget: feedback <= 1s on exceed: capture, fail\n"
                          "Budget: request PUT /api/v2/cart <= 3s on exceed: capture\n"
                          "Budget: settle <= 40s on exceed: flow slow")
        self.assertEqual(d["errors"], [])
        fb, rq, st = (d["budgets"][k] for k in ("feedback", "request PUT /api/v2/cart", "settle"))
        self.assertEqual((fb["limit"], fb["actions"], fb["flow"]), (1.0, ["capture", "fail"], None))
        self.assertEqual((rq["method"], rq["path"], rq["limit"], rq["actions"]), ("PUT", "/api/v2/cart", 3.0, ["capture"]))
        self.assertEqual((st["actions"], st["flow"]), ([], "slow"))

    def test_default_actions_fail_and_capture(self):
        _, d = self.parse("Budget: feedback <= 1s")
        self.assertEqual(d["budgets"]["feedback"]["actions"], ["fail", "capture"])

    def test_directive_lines_are_removed_from_text(self):
        rest, d = self.parse("Открой экран.\nBudget: feedback <= 1s\nAbort: 40s\nОжидание: список.\nRetries: 2\nMeasure: video")
        self.assertEqual(rest, "Открой экран.\nОжидание: список.")
        self.assertEqual((d["abort"], d["retries"], d["measure"]), (40.0, 2, "video"))

    def test_errors_do_not_stop_parsing(self):
        _, d = self.parse("Budget: feedback < 1s\nBudget: request PUT /x <= 1s on exceed: explode\nRetries: -1\nMeasure: gif\n"
                          "Capture: shot, video\nAbort: soon\nBudget: settle <= 5s")
        self.assertEqual(len(d["errors"]), 6, d["errors"])
        self.assertIn("settle", d["budgets"])

    def test_item_replaces_common_by_key(self):
        _, common = self.parse("Budget: feedback <= 1s\nBudget: request PUT /a <= 3s\nRetries: 0\nMeasure: default")
        _, item = self.parse("Budget: request PUT /a <= 25s on exceed: flow slow\nRetries: 2")
        m = budget.merge(common, item)
        self.assertEqual(m["budgets"]["feedback"]["limit"], 1.0)
        self.assertEqual(m["budgets"]["request PUT /a"]["limit"], 25.0)
        self.assertEqual((m["retries"], m["measure"]), (2, "default"))

    def test_find_budget_exact_pattern_and_none(self):
        _, d = self.parse("Budget: request * /api/*/cart <= 3s\nBudget: request GET /x <= 1s\nBudget: settle <= 5s")
        b = d["budgets"]
        self.assertEqual(budget.find_budget(b, "settle")["limit"], 5.0)
        self.assertEqual(budget.find_budget(b, "request PUT /api/v2/cart")["key"], "request * /api/*/cart")
        self.assertEqual(budget.find_budget(b, "request GET /x")["limit"], 1.0)
        self.assertIsNone(budget.find_budget(b, "request PUT /x"))
        self.assertIsNone(budget.find_budget(b, "feedback"))
        self.assertIsNone(budget.find_budget(b, "request broken"))

    def test_aliases_to_russian_keys(self):
        text = "Setup: cart asc=1\nCheck: на экране «A»\nInput: «x» → «Поиск»\nSetupX: no\n  Setup: indented"
        self.assertEqual(budget.canonical(text).splitlines(),
                         ["Подготовка пункта: cart asc=1", "Сверка: на экране «A»", "Ввод: «x» → «Поиск»", "SetupX: no", "  Setup: indented"])

    def test_flows(self):
        text = ("# T\n\n## Общее\nx\n\n## Пункт 1: a\nb\n\n## Flow slow-write\nCapture: shot, log\n"
                "Expect: на экране «4 / Корзина»; в логе «ok»\n\n## Flow other\nbody")
        f = budget.parse_flows(text)
        self.assertEqual(f["slow-write"]["capture"], ["shot", "log"])
        self.assertEqual(f["slow-write"]["expect"], ["на экране «4 / Корзина»", "в логе «ok»"])
        self.assertEqual(f["other"]["capture"], list(budget.PARTS))
        self.assertEqual(f["other"]["expect"], [])

    def test_validate_links_and_abort(self):
        _, d = self.parse("Budget: request PUT /a <= 25s on exceed: flow nope\nAbort: 10s")
        errs = budget.validate(d, {})
        self.assertEqual(len(errs), 2, errs)
        self.assertTrue(any("Flow nope" in e for e in errs))
        self.assertTrue(any("Abort" in e for e in errs))
        _, ok = self.parse("Budget: request PUT /a <= 25s on exceed: flow slow\nAbort: 40s")
        self.assertEqual(budget.validate(ok, {"slow": {"capture": [], "expect": [], "errors": []}}), [])


class WaitUntil(unittest.TestCase):
    def setUp(self):
        self.c = Clock()

    def wait(self, cond, **kw):
        return budget.wait_until(cond, "state", clock=self.c.time, sleep=self.c.sleep, **kw)

    def test_returns_as_soon_as_state_holds(self):
        calls = []
        w = self.wait(lambda: calls.append(1) or len(calls) >= 3, abort=30, poll=0.5)
        self.assertTrue(w.ok)
        self.assertEqual(w.elapsed, 1.0)
        self.assertFalse(w.exceeded)

    def test_abort_is_anomaly_not_exception(self):
        w = self.wait(lambda: False, abort=5, poll=1)
        self.assertFalse(w.ok)
        self.assertEqual(w.outcome, budget.ANOMALY)
        self.assertEqual(w.elapsed, 5)

    def test_budget_fires_once_and_wait_continues(self):
        fired = []
        w = self.wait(lambda: self.c.now >= 4, abort=30, budget=1.0, on_exceed=fired.append, poll=0.5)
        self.assertTrue(w.ok)
        self.assertTrue(w.exceeded)
        self.assertEqual(len(fired), 1)
        self.assertGreater(fired[0], 1.0)

    def test_within_budget_does_not_fire(self):
        fired = []
        w = self.wait(lambda: self.c.now >= 0.5, abort=30, budget=1.0, on_exceed=fired.append, poll=0.5)
        self.assertTrue(w.ok)
        self.assertEqual((fired, w.exceeded), ([], False))

    def test_cond_time_counts(self):
        def slow():
            self.c.now += 4          # дамп: 4 с внутри условия
            return self.c.now >= 8
        w = self.wait(slow, abort=30, poll=0)
        self.assertEqual(w.elapsed, 8)

    def test_abort_required(self):
        for bad in (None, 0, -1):
            with self.assertRaises(ValueError):
                self.wait(lambda: True, abort=bad)

    def test_record(self):
        r = self.wait(lambda: True, abort=1).record(step="3.1")
        self.assertEqual((r["what"], r["ok"], r["outcome"], r["step"]), ("state", True, "pass", "3.1"))


class Requests(unittest.TestCase):
    LOG = "\n".join([
        line("14:47:20.083", "request", "PUT", "/api/v2/cart"),
        line("14:47:21.234", "response", "PUT", "/api/v2/cart", 200, "abc"),
        line("14:47:22.000", "request", "GET", "/api/v2/cart?x=1"),
        line("14:47:22.800", "response", "GET", "/api/v2/cart", 200, "d"),
        line("14:47:30.000", "request", "PUT", "/api/v2/cart"),
        line("14:47:30.010", "error", "PUT", "/api/v2/cart", 500),
        line("14:47:40.000", "request", "PUT", "/api/v2/cart"),
        "garbage", ""])

    def test_pairs_by_method_and_path(self):
        r = budget.parse_requests(self.LOG)
        self.assertEqual([(x["method"], x["path"], x["dur"], x["kind"], x["status"]) for x in r], [
            ("PUT", "/api/v2/cart", 1.151, "response", "200"),
            ("GET", "/api/v2/cart", 0.8, "response", "200"),
            ("PUT", "/api/v2/cart", 0.01, "error", "500"),
            ("PUT", "/api/v2/cart", None, None, None)])

    def test_overlapping_same_key_pairs_in_order(self):
        log = "\n".join([line("10:00:00.000", "request", "PUT", "/c"), line("10:00:01.000", "request", "PUT", "/c"),
                         line("10:00:02.000", "response", "PUT", "/c", 200), line("10:00:05.000", "response", "PUT", "/c", 200)])
        self.assertEqual([x["dur"] for x in budget.parse_requests(log)], [2.0, 4.0])

    def test_midnight(self):
        log = line("23:59:59.500", "request", "PUT", "/c") + "\n" + line("00:00:00.700", "response", "PUT", "/c", 200)
        self.assertEqual(budget.parse_requests(log)[0]["dur"], 1.2)

    def test_exceeded_open_and_error_end(self):
        b = {"request PUT /api/v2/cart": budget.parse_budget("request PUT /api/v2/cart <= 1s")}
        res = budget.evaluate_requests(self.LOG, b)
        self.assertEqual(res["checked"], 2)
        self.assertEqual([(e["dur"], e["kind"]) for e in res["exceeded"]], [(1.151, "response")])
        self.assertEqual(len(res["open"]), 1)

    def test_wildcards(self):
        b = {"request * /api/*/cart": budget.parse_budget("request * /api/*/cart <= 0.5s")}
        res = budget.evaluate_requests(self.LOG, b)
        self.assertEqual(sorted(e["dur"] for e in res["exceeded"]), [0.8, 1.151])


class EvidenceSet(unittest.TestCase):
    def test_capture_order_files_meta_and_limit(self):
        order = []

        def part(name, data):
            return lambda: order.append(name) or data
        ev = budget.Evidence(tmpdir() / "evidence", limit=2)
        parts = {"log": part("log", "L"), "dump": part("dump", '{"nodes": []}'), "shot": part("shot", b"\x89PNG")}
        d = ev.capture("5_request", parts, meta={"budget": "request PUT /c", "actual": 3.2})
        self.assertEqual(order, ["shot", "dump", "log"])
        self.assertEqual((d / "shot.png").read_bytes(), b"\x89PNG")
        self.assertEqual((d / "log.txt").read_text(), "L")
        meta = json.loads((d / "meta.json").read_text())
        self.assertEqual((meta["budget"], meta["actual"], sorted(meta["parts"])), ("request PUT /c", 3.2, ["dump", "log", "shot"]))
        self.assertIsNotNone(ev.capture("6", parts))
        self.assertIsNone(ev.capture("7", parts))
        self.assertEqual(ev.count(), 2)

    def test_part_failure_is_recorded_and_does_not_stop_others(self):
        def boom():
            raise RuntimeError("uiautomator не отвечает")
        ev = budget.Evidence(tmpdir() / "e")
        d = ev.capture("x", {"shot": boom, "log": lambda: "ok"})
        meta = json.loads((d / "meta.json").read_text())
        self.assertIn("uiautomator", meta["parts"]["shot"]["error"])
        self.assertEqual((d / "log.txt").read_text(), "ok")
        self.assertFalse((d / "shot.png").exists())

    def test_wanted_subset(self):
        ev = budget.Evidence(tmpdir() / "e")
        d = ev.capture("x", {"shot": lambda: b"1", "dump": lambda: "2", "log": lambda: "3"}, wanted=["log"])
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["log.txt", "meta.json"])


if __name__ == "__main__":
    unittest.main()
