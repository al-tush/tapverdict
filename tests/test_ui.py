#!/usr/bin/env python3
"""tapverdict/ui.py на синтетических XML-дампах: разбор, поиск по тексту и идентификатору, ожидание в tap
и wait, команды. adb подменён в процессе; отдельный класс - поддельный adb в HOME."""
import base64
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import unittest
from unittest import mock
from xml.sax.saxutils import quoteattr

import helpers
from tapverdict import ui


def node(text="", bounds="[0,0][100,50]", cls="android.view.View", **attrs):
    a = {"text": text, "bounds": bounds, "class": cls}
    a.update({k.replace("_", "-"): v for k, v in attrs.items()})
    return "<node " + " ".join(f"{k}={quoteattr(v)}" for k, v in a.items()) + " />"


def dump(*nodes):
    root = '<node bounds="[0,0][1000,2000]" class="android.widget.FrameLayout">' + "".join(nodes) + "</node>"
    return ("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">" + root
            + "</hierarchy>UI hierchary dumped to: /dev/tty\n")


class Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s


class Base(unittest.TestCase):
    def setUp(self):
        self.dumps = [dump()]   # очередной дамп; последний повторяется
        self.dump_count = 0
        self.calls = []
        self.shell = {}         # «команда одной строкой» -> вывод
        self.clock = Clock()
        self.log = helpers.tmpdir() / "ui.jsonl"
        for p in (mock.patch.object(ui, "adb", self.fake_adb), mock.patch.object(ui.time, "time", self.clock.time),
                  mock.patch.object(ui.time, "sleep", self.clock.sleep),
                  mock.patch.dict(os.environ, {"UI_LOG": str(self.log)})):
            p.start()
            self.addCleanup(p.stop)

    def fake_adb(self, *args, binary=False, check=True):
        if args[:3] == ("exec-out", "uiautomator", "dump"):
            self.dump_count += 1
            return self.dumps.pop(0) if len(self.dumps) > 1 else self.dumps[0]
        self.calls.append(args)
        if binary:
            return b"\x89PNG-fake"
        return self.shell.get(" ".join(args), "")

    def run_ui(self, *argv):
        """(код выхода или сообщение sys.exit, stdout)"""
        out = io.StringIO()
        code = 0
        with mock.patch.object(sys, "argv", ["ui.py", *argv]), contextlib.redirect_stdout(out):
            try:
                ui.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def journal(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()]


class ParseTest(Base):
    def test_label_priority_and_geometry(self):
        self.dumps = [dump(node("Title", "[10,20][110,60]", **{"content_desc": "desc", "hint": "h"}),
                           node("  ", content_desc="Description", hint="h"),
                           node("", hint="Type here", cls="android.widget.EditText", focused="true"),
                           node("two\nlines", clickable="true"))]
        ns = ui.nodes()[1:]
        self.assertEqual(["Title", "Description", "Type here", "two / lines"], [n["label"] for n in ns])
        self.assertEqual((60, 40, 100, 40, 10, 20, 110, 60), tuple(ns[0][k] for k in ("x", "y", "w", "h", "x0", "y0", "x1", "y1")))
        self.assertEqual(("EditText", True, True), (ns[2]["cls"], ns[2]["focused"], ns[3]["click"]))

    def test_checked_only_for_checkable(self):
        self.dumps = [dump(node("on", checkable="true", checked="true"), node("off", checkable="true", checked="false"),
                           node("plain", checkable="false", checked="false"))]
        self.assertEqual([True, False, None], [n["checked"] for n in ui.nodes()[1:]])

    def test_identifier_excludes_native_resource_id(self):
        self.dumps = [dump(node("a", resource_id="submit_button"), node("b", resource_id="com.example.demo:id/title"))]
        self.assertEqual(["submit_button", ""], [n["id"] for n in ui.nodes()[1:]])

    def test_node_without_bounds_skipped(self):
        self.dumps = [dump(node("bad", bounds=""), node("good"))]
        self.assertEqual(["", "good"], [n["label"] for n in ui.nodes()])

    def test_retries_until_xml(self):
        self.dumps = ["ERROR: could not get idle state.\n", "", dump(node("late"))]
        self.assertEqual("late", ui.nodes()[-1]["label"])
        self.assertEqual(3, self.dump_count)

    def test_gives_up_after_three(self):
        self.dumps = ["ERROR\n"]
        self.assertEqual([], ui.nodes())
        self.assertEqual(3, self.dump_count)


class FindTest(Base):
    def setUp(self):
        super().setUp()
        self.dumps = [dump(node("Open List"), node("List"), node("Список записей"),
                           node("", resource_id="Cart_Button"), node("x", resource_id="com.example.demo:id/native"))]

    def labels(self, *a, **kw):
        return [n["label"] for n in ui.find(*a, **kw)]

    def test_substring_ignores_case(self):
        self.assertEqual(["Open List", "List"], self.labels("lIsT"))
        self.assertEqual(["Список записей"], self.labels("СПИСОК"))

    def test_exact(self):
        self.assertEqual(["List"], self.labels("list", exact=True))

    def test_identifier_equals_not_substring(self):
        self.assertEqual(["Cart_Button"], [n["id"] for n in ui.find("cart_button")])
        self.assertEqual(["Cart_Button"], [n["id"] for n in ui.find("cart_button", exact=True)])
        self.assertEqual([], ui.find("cart"))
        self.assertEqual([], ui.find("com.example.demo:id/native"))

    def test_command(self):
        code, out = self.run_ui("find", "list")
        self.assertEqual((0, 2), (code, len(out.splitlines())))
        code, out = self.run_ui("find", "missing")
        self.assertEqual((1, ""), (code, out))
        self.assertEqual([2, 0], [r["found"] for r in self.journal()])


class DumpTest(Base):
    def setUp(self):
        super().setUp()
        self.dumps = [dump(node("Title"), node(""), node("", clickable="true"), node("", resource_id="spinner"),
                           node("Sw", cls="android.widget.Switch", checkable="true", checked="true", clickable="true"))]

    def test_compact_hides_empty_nodes(self):
        _, out = self.run_ui("dump")
        self.assertEqual(["0 | Title | View |  | 50,25",
                          "1 |  | View | клик | 50,25",
                          "2 |  | View |  | 50,25 | id=spinner",
                          "3 | Sw | Switch вкл | клик | 50,25"], out.splitlines())

    def test_all(self):
        _, out = self.run_ui("dump", "--all")
        self.assertEqual(6, len(out.splitlines()))

    def test_json_has_screen_size_from_root(self):
        _, out = self.run_ui("dump", "--json")
        d = json.loads(out)
        self.assertEqual((1000, 2000, 4), (d["w"], d["h"], len(d["nodes"])))
        self.assertEqual({"label", "cls", "click", "x0", "y0", "x1", "y1"}, set(d["nodes"][0]))

    def test_json_without_dump(self):
        self.dumps = ["ERROR\n"]
        _, out = self.run_ui("dump", "--json")
        self.assertEqual({"w": 0, "h": 0, "nodes": []}, json.loads(out))


class TapTest(Base):
    def test_taps_center_of_nth(self):
        self.dumps = [dump(node("Item", "[0,0][100,100]"), node("Item", "[0,200][100,300]"))]
        code, _ = self.run_ui("tap", "item", "--nth", "1")
        self.assertEqual(0, code)
        self.assertEqual([("shell", "input", "tap", "50", "250")], self.calls)
        self.assertEqual((True, "Item", 50, 250), tuple(self.journal()[0][k] for k in ("ok", "label", "x", "y")))

    def test_waits_for_appearance(self):
        self.dumps = [dump(), dump(), dump(node("Later"))]
        code, _ = self.run_ui("tap", "Later")
        self.assertEqual(0, code)
        self.assertEqual((3, 1.0), (self.dump_count, self.clock.now))
        self.assertEqual(1, len(self.calls))

    def test_waits_for_enough_matches(self):
        self.dumps = [dump(node("Item")), dump(node("Item"), node("Item", "[0,200][100,300]"))]
        code, _ = self.run_ui("tap", "Item", "--nth", "1")
        self.assertEqual((0, [("shell", "input", "tap", "50", "250")]), (code, self.calls))

    def test_default_limit_five_seconds(self):
        code, _ = self.run_ui("tap", "nothing")
        self.assertIn("не найдено", code)
        self.assertEqual((5.0, []), (self.clock.now, self.calls))
        self.assertEqual((False, 0), (self.journal()[0]["ok"], self.journal()[0]["found"]))

    def test_explicit_timeout(self):
        self.run_ui("tap", "nothing", "--timeout", "1")
        self.assertEqual(1.0, self.clock.now)

    def test_zero_timeout_single_attempt(self):
        self.run_ui("tap", "nothing", "--timeout", "0")
        self.assertEqual((1, 0.0), (self.dump_count, self.clock.now))

    def test_tapxy(self):
        self.run_ui("tapxy", "11", "22")
        self.assertEqual([("shell", "input", "tap", "11", "22")], self.calls)


class WaitTest(Base):
    def test_appears(self):
        self.dumps = [dump(), dump(node("Ready"))]
        code, out = self.run_ui("wait", "Ready")
        self.assertEqual((0, "ok за 0.5 с\n"), (code, out))

    def test_gone(self):
        self.dumps = [dump(node("Loading")), dump(node("Loading")), dump()]
        code, _ = self.run_ui("wait", "Loading", "--gone")
        self.assertEqual((0, 1.0), (code, self.clock.now))

    def test_default_timeout_twenty_seconds(self):
        code, _ = self.run_ui("wait", "nothing")
        self.assertIn("таймаут", code)
        self.assertEqual(20.0, self.clock.now)
        self.assertFalse(self.journal()[0]["ok"])


class InputTest(Base):
    IME = "shell settings get secure default_input_method"

    def test_key_uppercased(self):
        self.run_ui("key", "back")
        self.assertEqual([("shell", "input", "keyevent", "KEYCODE_BACK")], self.calls)

    def test_type_through_adbkeyboard(self):
        self.shell[self.IME] = "com.android.adbkeyboard/.AdbIME\n"
        code, _ = self.run_ui("type", "привет мир", "--clear")
        self.assertEqual(0, code)
        self.assertEqual(("shell", "am", "broadcast", "-a", "ADB_CLEAR_TEXT"), self.calls[1])
        self.assertEqual("ADB_INPUT_B64", self.calls[2][4])
        self.assertEqual("привет мир", base64.b64decode(self.calls[2][-1]).decode())

    def test_type_ascii_without_adbkeyboard(self):
        self.shell[self.IME] = "com.example.ime/.Ime\n"
        self.run_ui("type", "two words")
        self.assertEqual(("shell", "input", "text", "two%swords"), self.calls[-1])

    def test_type_cyrillic_without_adbkeyboard(self):
        code, _ = self.run_ui("type", "привет")
        self.assertIn("ADBKeyBoard", code)
        self.assertEqual(1, len(self.calls))   # только запрос клавиатуры

    # НАЙДЕНО: ui.py, ветка type без ADBKeyBoard: adb shell склеивает аргументы и отдаёт их shell устройства,
    # а экранируется только пробел - «a&b», «x;y», «it's» разбираются shell-ом, а не вводятся.
    @unittest.expectedFailure
    def test_type_ascii_shell_metacharacters_reach_input_verbatim(self):
        for text in ("a&b", "x;y", "it's"):
            self.calls.clear()
            self.run_ui("type", text)
            device = shlex.shlex(" ".join(self.calls[-1][1:]), posix=True, punctuation_chars=True)
            device.whitespace_split = True
            self.assertEqual(["input", "text", text], list(device))

    def swipe(self, size, *argv):
        self.shell["shell wm size"] = size
        self.calls.clear()
        self.run_ui("swipe", *argv)
        return self.calls[-1]

    def test_swipe_directions_and_distance(self):
        size = "Physical size: 1000x2000\n"
        self.assertEqual(("shell", "input", "swipe", "500", "1500", "500", "500", "300"), self.swipe(size, "up"))
        self.assertEqual(("500", "800", "500", "1200"), self.swipe(size, "down", "--dist", "0.2")[3:7])

    # НАЙДЕНО: ui.py, swipe берёт первое «WxH» из `wm size` - при заданном Override size это физический
    # размер, а координаты input - в переопределённом.
    @unittest.expectedFailure
    def test_swipe_uses_override_size(self):
        got = self.swipe("Physical size: 1000x2000\nOverride size: 500x1000\n", "up")
        self.assertEqual(("250", "750", "250", "250"), got[3:7])

    def test_shot_writes_bytes(self):
        path = helpers.tmpdir() / "s.png"
        code, out = self.run_ui("shot", str(path))
        self.assertEqual((0, str(path) + "\n"), (code, out))
        self.assertEqual(b"\x89PNG-fake", path.read_bytes())

    def test_screen(self):
        key = "shell dumpsys activity activities"
        self.shell[key] = "  topResumedActivity=ActivityRecord{1a2b u0 com.example.demo/.MainActivity t7}\n"
        self.assertEqual("com.example.demo/.MainActivity\n", self.run_ui("screen")[1])
        self.shell[key] = ""
        self.assertEqual("?\n", self.run_ui("screen")[1])

    def test_unknown_command(self):
        code, _ = self.run_ui("nope")
        self.assertIn("ui.py dump", code)

    def test_no_journal_without_ui_log(self):
        del os.environ["UI_LOG"]
        self.run_ui("key", "home")
        self.assertFalse(self.log.exists())


class RealAdbPathTest(unittest.TestCase):
    """Настоящий вызов процесса: adb берётся из $HOME/Library/Android/sdk - здесь это заглушка."""

    def setUp(self):
        self.home = helpers.tmpdir()
        tools = self.home / "Library" / "Android" / "sdk" / "platform-tools"
        tools.mkdir(parents=True)
        (tools / "adb").write_text('#!/bin/sh\necho "$@" >> "$HOME/calls"\n'
                                   'case "$*" in *BOOM*) echo "device offline" >&2; exit 1;; esac\n')
        (tools / "adb").chmod(0o755)

    def run_ui(self, *argv, serial="emulator-0000"):
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        if serial:
            env["ANDROID_SERIAL"] = serial
        return subprocess.run([sys.executable, str(helpers.ROOT / "tapverdict" / "ui.py"), *argv],
                              capture_output=True, text=True, env=env)

    def test_serial_is_passed(self):
        self.assertEqual(0, self.run_ui("key", "back").returncode)
        self.assertEqual("-s emulator-0000 shell input keyevent KEYCODE_BACK\n", (self.home / "calls").read_text())

    def test_without_serial_adb_not_called(self):
        r = self.run_ui("key", "back", serial=None)
        self.assertEqual(1, r.returncode)
        self.assertIn("ANDROID_SERIAL", r.stderr)
        self.assertFalse((self.home / "calls").exists())

    def test_adb_failure_reported(self):
        r = self.run_ui("key", "boom")
        self.assertEqual(1, r.returncode)
        self.assertIn("device offline", r.stderr)


if __name__ == "__main__":
    unittest.main()
