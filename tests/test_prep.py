#!/usr/bin/env python3
"""prep.py на заглушке adb: ui.adb, ui.nodes и время подменены в процессе."""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import helpers  # noqa: E402

PLUGINS = """
def register(api):
    api.prep("seed", lambda a: a if len(a) == 1 else None, lambda h, a: h.say("seed " + a[0]))
    api.prep("batch", lambda a: a, lambda h, b: h.say("batch %r" % b), stage="after_overlays")
    api.prep("stuck", lambda a: a, lambda h, a: h.wait_until(lambda: False, "stuck state", abort=3))
"""
# настоящие SDK, замки и переопределения конфига из окружения тесту не нужны
os.environ.update(HOME=str(helpers.tmpdir()), EMU_LOCK_DIR=str(helpers.tmpdir()))
for name in ("APP_PKG", "MP_REPO", "ANDROID_SERIAL"):
    os.environ.pop(name, None)
ADAPTER = helpers.make_adapter(plugins=PLUGINS, home_text="Items", overlays={"Welcome": "BACK"})

from tapverdict import plugins, prep, ui  # noqa: E402
from tapverdict.plugins import REG  # noqa: E402

plugins.load()
PKG = "com.example.demo"


def task(body):
    p = helpers.tmpdir() / "t.md"
    p.write_text(f"# T\n\n## Подготовка\n{body}\n## Пункт 1: x\ngrant location\n")
    return p


class Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        self.now += 0.01
        return self.now

    monotonic = time

    def sleep(self, s):
        self.now += s


class Stub:
    """Устройство: команды adb пишутся в cmds, экран - список подписей."""

    def __init__(self):
        self.cmds, self.screen = [], ["Items"]
        self.installed = True
        self.activity = ".MainActivity"
        self.ime = "com.example/.Keyboard"
        self.after_key = None

    def adb(self, *a, **kw):
        line = " ".join(a[1:] if a[0] == "shell" else a)
        self.cmds.append(line)
        if line.startswith("pm path"):
            return f"package:/data/{PKG}.apk\n" if self.installed else ""
        if line.startswith("dumpsys package"):
            return "  versionName=1.2.3\n"
        if line.startswith("dumpsys activity"):
            return f"  topResumedActivity=ActivityRecord{{1 u0 {PKG}/{self.activity} t1}}\n"
        if line.startswith("settings get"):
            return self.ime + "\n"
        if line.startswith("input keyevent") and self.after_key is not None:
            self.screen = self.after_key
        return ""

    def nodes(self):
        return [{"label": t, "x": 5, "y": 7 + i} for i, t in enumerate(self.screen)]


class Base(unittest.TestCase):
    def setUp(self):
        self.dev = Stub()
        self.art = helpers.tmpdir()
        for p in (mock.patch.object(ui, "adb", self.dev.adb), mock.patch.object(ui, "nodes", self.dev.nodes),
                  mock.patch.object(ui, "log"), mock.patch.object(prep, "time", Clock()),
                  mock.patch.object(prep, "_snap", None), mock.patch.dict(os.environ, {"ART": str(self.art)})):
            p.start()
            self.addCleanup(p.stop)

    def main(self, *argv):
        out, code = io.StringIO(), 0
        with mock.patch.object(sys, "argv", ["prep.py", *map(str, argv)]), contextlib.redirect_stdout(out):
            try:
                prep.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue().splitlines()

    def index(self, sub):
        return next(i for i, c in enumerate(self.dev.cmds) if sub in c)

    def changed(self):
        f = self.art / "restore.txt"
        return f.read_text().split() if f.is_file() else []


class Parsing(unittest.TestCase):
    def test_core_lines(self):
        for line, want in (("installed", ("installed", [])), ("grant camera", ("grant", ["camera"])),
                           ("deny  location", ("deny", ["location"])), ("network off", ("network", ["off"])),
                           ("font_scale 1.3", ("font_scale", ["1.3"])), ("font_scale 2", ("font_scale", ["2"])),
                           ("seed full", ("seed", ["full"]))):
            self.assertEqual(prep.parse_line(line), want, line)

    def test_rejected_lines(self):
        for line in ("installed now", "grant microphone", "grant", "network up", "network on off",
                     "font_scale big", "font_scale 1.", "font_scale 10", "seed", "seed a b", "unknown"):
            with self.assertRaises(prep.Fail, msg=line):
                prep.parse_line(line)

    def test_section_without_code_block(self):
        path = task("# comment\n\ngrant camera\nnetwork off\n")
        self.assertEqual(prep.parse(path), [("grant", ["camera"]), ("network", ["off"])])

    def test_code_block_hides_prose(self):
        path = task("Prose about it.\n```sh\n# c\nfont_scale 1.5\n```\nMore prose.\n")
        self.assertEqual(prep.parse(path), [("font_scale", ["1.5"])])

    def test_missing_section(self):
        p = helpers.tmpdir() / "t.md"
        p.write_text("# T\n## Общее\nx\n")
        with self.assertRaisesRegex(prep.Fail, "нет раздела"):
            prep.parse(p)


class Order(Base):
    def test_fixed_order_regardless_of_file_order(self):
        code, out = self.main(task("batch a\nseed one\nnetwork off\nfont_scale 1.3\nbatch b\ndeny camera\n"
                                   "grant notifications\n"))
        self.assertEqual(code, 0, out)
        said = [x for x in out if not x.startswith("prep ok")]
        self.assertEqual(said, [f"installed: {PKG} 1.2.3", "deny camera", "grant notifications", "запуск: Items",
                                "network off", "font_scale 1.3", "seed one", "batch [['a'], ['b']]"])
        self.assertTrue(out[-1].startswith("prep ok за"))
        self.assertLess(self.index("pm grant"), self.index("am force-stop"))
        self.assertLess(self.index("am force-stop"), self.index(f"am start -n {PKG}/.MainActivity"))
        self.assertLess(self.index("am start"), self.index("svc wifi disable"))
        self.assertEqual(self.changed(), ["network", "font_scale"])

    def test_permission_commands(self):
        self.main(task("grant location\ndeny camera\n"))
        for p in ("ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION"):
            self.assertIn(f"pm grant {PKG} android.permission.{p}", self.dev.cmds)
        self.assertIn(f"pm revoke {PKG} android.permission.CAMERA", self.dev.cmds)
        self.assertIn(f"pm set-permission-flags {PKG} android.permission.CAMERA user-set user-fixed", self.dev.cmds)

    def test_dry_run_touches_nothing(self):
        code, out = self.main(task("grant camera\nnetwork off\n"), "--dry")
        self.assertEqual((code, out, self.dev.cmds), (0, ["grant camera", "network off"], []))

    def test_overlay_closed_by_its_key(self):
        self.dev.screen, self.dev.after_key = ["Items", "Welcome"], ["Items"]
        code, out = self.main(task("installed\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("оверлей «Welcome» закрыт (BACK)", out)
        self.assertEqual(self.dev.cmds.count("input keyevent KEYCODE_BACK"), 1)

    def test_no_key_without_overlay(self):
        self.dev.screen = ["Items", "Welcome back"]
        self.main(task("installed\n"))
        self.assertFalse([c for c in self.dev.cmds if c.startswith("input keyevent")])


class Errors(Base):
    def fails(self, body, text):
        code, out = self.main(task(body))
        self.assertEqual(code, 1, out)
        self.assertTrue(out[-1].startswith("prep FAIL: "), out)
        self.assertIn(text, out[-1])

    def test_unparsed_line_before_any_device_command(self):
        self.fails("grant camera\nreboot\n", "не разобрана строка")
        self.assertEqual(self.dev.cmds, [])

    def test_not_installed(self):
        self.dev.installed = False
        self.fails("grant camera\n", "не установлен")
        self.assertEqual(len(self.dev.cmds), 1)

    def test_system_permission_dialog(self):
        self.dev.activity = "com.android.permissioncontroller/.Grant"
        self.fails("installed\n", "системный запрос разрешения")

    def test_start_screen_never_appears(self):
        self.dev.screen = ["Loading"]
        self.fails("installed\n", "не пришло на стартовый экран")

    def test_overlay_does_not_lead_home(self):
        self.dev.screen, self.dev.after_key = ["Welcome"], []
        self.fails("installed\n", "по оверлею нет главной")

    def test_not_home_at_end(self):
        self.dev.screen = ["Items archive"]
        self.fails("installed\n", "не на главной")

    def test_adb_timeout(self):
        with mock.patch.object(ui, "adb", side_effect=subprocess.TimeoutExpired("adb", 5)):
            self.fails("installed\n", "таймаут")

    def test_no_arguments_prints_usage(self):
        code, _ = self.main()
        self.assertIn("--restore", code)


class ItemStep(Base):
    def test_network_off_is_remembered(self):
        code, out = self.main("--item", "network off")
        self.assertEqual((code, out), (0, ["network off", "prep ok"]))
        self.assertEqual(self.dev.cmds, ["svc wifi disable", "svc data disable"])
        self.assertEqual(self.changed(), ["network"])

    def test_defaults_are_not_remembered(self):
        self.main("--item", "network on")
        self.main("--item", "font_scale 1.0")
        self.assertEqual(self.changed(), [])

    def test_app_is_not_restarted(self):
        self.main("--item", "seed x")
        self.main("--item", "grant camera")
        self.assertFalse([c for c in self.dev.cmds if c.startswith("am ")])

    def test_after_overlays_plugin_waits_and_closes_overlay(self):
        self.dev.screen, self.dev.after_key = ["Items", "Welcome"], ["Items"]
        code, out = self.main("--item", "batch a b")
        self.assertEqual((code, out), (0, ["оверлей «Welcome» закрыт (BACK)", "batch [['a', 'b']]", "prep ok"]))

    def test_after_launch_plugin_gets_args(self):
        self.assertEqual(self.main("--item", "seed x"), (0, ["seed x", "prep ok"]))

    def test_bad_item(self):
        code, out = self.main("--item", "network maybe")
        self.assertEqual(code, 1)
        self.assertIn("prep FAIL", out[-1])
        self.assertEqual(self.dev.cmds, [])


class Restore(Base):
    def test_restores_network_and_font_once(self):
        self.main("--item", "network off")
        self.main("--item", "font_scale 1.5")
        self.dev.cmds.clear()
        code, out = self.main("--restore")
        self.assertEqual((code, out), (0, ["network on", "font_scale 1.0"]))
        self.assertEqual(self.dev.cmds, ["svc wifi enable", "svc data enable", "settings put system font_scale 1.0"])
        self.assertFalse((self.art / "restore.txt").exists())
        self.dev.cmds.clear()
        self.main("--restore")
        self.assertEqual(self.dev.cmds, [])

    def test_only_changed_things(self):
        self.main("--item", "font_scale 1.5")
        self.assertEqual(self.main("--restore")[1], ["font_scale 1.0"])

    def test_adapter_restore_hook(self):
        with mock.patch.object(REG, "restores", [lambda h: h.say("adapter restored")]):
            self.assertEqual(self.main("--restore")[1], ["adapter restored"])


class ScreenHelpers(Base):
    def test_tap_by_text_and_missing(self):
        self.dev.screen = ["Open item", "Open item"]
        prep.tap("open", nth=1)
        self.assertIn("input tap 5 8", self.dev.cmds)
        with self.assertRaisesRegex(prep.Fail, "не найдено"):
            prep.tap("open", exact=True)

    def test_action_drops_cached_tree(self):
        self.assertTrue(prep.find("Items"))
        self.dev.screen = ["Other"]
        self.assertTrue(prep.find("Items"))
        prep.act("tap", "1", "1")
        self.assertFalse(prep.find("Items"))

    def test_wait_any(self):
        self.assertEqual(prep.wait_any(["Nope", "item"]), "item")
        self.assertIsNone(prep.wait_any(["item"], timeout=2, exact=True))

    def test_type_plain_ascii(self):
        prep.type_text("two words")
        self.assertIn("input text two%swords", self.dev.cmds)

    def test_type_non_ascii_needs_adbkeyboard(self):
        with self.assertRaisesRegex(prep.Fail, "ADBKeyBoard"):
            prep.type_text("чай")
        self.dev.ime = "com.android.adbkeyboard/.AdbIME"
        prep.type_text("чай")
        self.assertIn("am broadcast -a ADB_INPUT_B64 --es msg 0YfQsNC5", self.dev.cmds)


class WaitUntil(Base):
    """prep.wait_until: бюджет и предел из директив пункта, набор доказательств, строка BUDGET, Anomaly."""
    DIRS = {"budgets": {"settle": {"key": "settle", "metric": "settle", "limit": 3.0, "actions": ["fail", "capture"],
                                   "flow": "slow"}}}

    def setUp(self):
        super().setUp()
        self.ev = helpers.tmpdir() / "evidence"
        self.env({"TAPVERDICT_EVIDENCE": str(self.ev), "EMU_STEP": "1.2", "TAPVERDICT_DIRECTIVES": json.dumps(self.DIRS)})

    def env(self, values):
        p = mock.patch.dict(os.environ, values)
        p.start()
        self.addCleanup(p.stop)

    def wait(self, cond, abort=30, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                w = prep.wait_until(cond, "state", abort, **kw)
            except prep.Anomaly as e:
                return e, out.getvalue().splitlines()
        return w, out.getvalue().splitlines()

    def event(self, lines):
        return json.loads(next(x for x in lines if x.startswith("BUDGET "))[7:])

    def test_within_budget_is_silent_and_takes_nothing(self):
        w, out = self.wait(lambda: True)
        self.assertEqual((w.ok, w.exceeded, out), (True, False, []))
        self.assertFalse(self.ev.exists())

    def test_exceeded_budget_takes_evidence_and_reports_event(self):
        w, out = self.wait(lambda: prep.time.now >= 5)
        self.assertEqual((w.ok, w.exceeded), (True, True))
        ev = self.event(out)
        self.assertEqual((ev["budget"], ev["limit"], ev["exceeded"], ev["flow"], ev["evidence"]),
                         ("settle", 3.0, True, "slow", "evidence/1.2_settle"))
        d = self.ev / "1.2_settle"
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["dump.json", "log.txt", "meta.json", "shot.png"])
        self.assertIn('"nodes"', (d / "dump.json").read_text())
        self.assertTrue(any(c.startswith("exec-out screencap -p") or "screencap" in c for c in self.dev.cmds))
        self.assertTrue(any(c.startswith("logcat -d -v threadtime -T") for c in self.dev.cmds))

    def test_abort_raises_anomaly_and_reports_event(self):
        e, out = self.wait(lambda: False, abort=10)
        self.assertIsInstance(e, prep.Anomaly)
        self.assertTrue(str(e).startswith("anomaly: state"), str(e))
        ev = self.event(out)
        self.assertEqual((ev["ok"], ev["outcome"]), (False, "anomaly"))

    def test_task_abort_replaces_adapter_value(self):
        self.env({"TAPVERDICT_DIRECTIVES": json.dumps({**self.DIRS, "abort": 4.0})})
        e, _ = self.wait(lambda: False, abort=100)
        self.assertIn("предел 4 с", str(e))

    def test_without_capture_action_or_evidence_dir_nothing_is_taken(self):
        dirs = {"budgets": {"settle": {**self.DIRS["budgets"]["settle"], "actions": ["fail"]}}}
        self.env({"TAPVERDICT_DIRECTIVES": json.dumps(dirs)})
        w, out = self.wait(lambda: prep.time.now >= 5)
        self.assertTrue(w.exceeded)
        self.assertFalse(self.ev.exists())
        self.assertIsNone(self.event(out)["evidence"])

    def test_named_budget_key(self):
        key = "request PUT /api/v2/cart"
        dirs = {"budgets": {key: {"key": key, "metric": "request", "limit": 1.0, "actions": ["capture"], "flow": None}}}
        self.env({"TAPVERDICT_DIRECTIVES": json.dumps(dirs)})
        w, out = self.wait(lambda: prep.time.now >= 2, key=key)
        self.assertEqual(self.event(out)["budget"], key)
        self.assertTrue((self.ev / "1.2_request_PUT_api_v2_cart").is_dir())

    def test_abort_without_budget_still_takes_evidence(self):
        self.env({"TAPVERDICT_DIRECTIVES": "{}"})
        e, out = self.wait(lambda: False, abort=5)
        self.assertIsInstance(e, prep.Anomaly)
        self.assertEqual(self.event(out)["evidence"], "evidence/1.2_settle_abort")
        meta = json.loads((self.ev / "1.2_settle_abort" / "meta.json").read_text())
        self.assertEqual((meta["abort"], meta["what"]), (5, "state"))

    def test_abort_without_evidence_dir_takes_nothing(self):
        self.env({"TAPVERDICT_DIRECTIVES": "{}"})
        with mock.patch.dict(os.environ):
            os.environ.pop("TAPVERDICT_EVIDENCE")
            e, out = self.wait(lambda: False, abort=5)
        self.assertIsNone(self.event(out)["evidence"])
        self.assertFalse(self.ev.exists())

    def test_pattern_budget_matches_concrete_request_key(self):
        dirs = {"budgets": {"request * /api/*/cart": {"key": "request * /api/*/cart", "metric": "request", "method": "*",
                                                       "path": "/api/*/cart", "limit": 1.0, "actions": ["capture"], "flow": None}}}
        self.env({"TAPVERDICT_DIRECTIVES": json.dumps(dirs)})
        w, out = self.wait(lambda: prep.time.now >= 2, key="request PUT /api/v2/cart")
        self.assertTrue(w.exceeded)
        self.assertEqual(self.event(out)["budget"], "request * /api/*/cart")

    def test_plugin_wait_that_never_ends_fails_item_as_anomaly(self):
        code, out = self.main("--item", "stuck")
        self.assertEqual(code, 1)
        self.assertTrue(any(x.startswith("prep FAIL: anomaly: stuck state") for x in out), out)
        self.assertTrue(any(x.startswith("BUDGET ") for x in out))


if __name__ == "__main__":
    unittest.main()
