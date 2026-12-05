#!/usr/bin/env python3
"""Действия на Android-эмуляторе/устройстве по тексту элементов, без координат вручную.

Устройство - из ANDROID_SERIAL (взять замок emu/lock.sh до запуска). adb - вне песочницы.
Каждое действие дописывается строкой JSON в журнал UI_LOG (если задан): время, команда,
аргументы, результат. Журнал механический - на него ссылается отчёт агента.

  ui.py dump [--all] [--json]      компактный список элементов: n | текст | класс [вкл|выкл] | клик | центр x,y
                                   (вкл/выкл - у переключателей, флажков, радиокнопок); --json - с границами
                                   узлов и размером экрана (так пишется дамп для сверщика)
  ui.py find <текст>               элементы, где текст/content-desc/hint содержит подстроку (без учёта регистра)
                                   или идентификатор (Semantics(identifier) в resource-id) равен тексту.
                                   hint пишет не всякий uiautomator: на образе API 34 атрибута нет, на 37 есть
  ui.py tap <текст> [--nth N] [--exact] [--timeout 5]   тап по центру N-го найденного; ждёт появления
  ui.py tapxy <x> <y>
  ui.py type <текст> [--clear]     ввод в поле в фокусе; кириллица - через клавиатуру ADBKeyBoard (если выбрана)
  ui.py key <BACK|ENTER|HOME|...>
  ui.py swipe up|down [--dist 0.5]
  ui.py wait <текст> [--timeout 20] [--gone]   ждать появления (или исчезновения) элемента
  ui.py shot <файл.png>
  ui.py screen                     имя текущей activity
"""
import argparse
import base64
import json
import os
import re
import shlex
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

ADB = os.path.expanduser("~/Library/Android/sdk/platform-tools/adb")


def adb(*args, binary=False, check=True):
    serial = os.environ.get("ANDROID_SERIAL")
    if not serial:
        sys.exit("ANDROID_SERIAL не задан: сначала emu/lock.sh acquire")
    r = subprocess.run([ADB, "-s", serial, *args], capture_output=True, check=False)
    if check and r.returncode:
        sys.exit(f"adb {' '.join(args)}: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout if binary else r.stdout.decode(errors="replace")


def log(cmd, **kw):
    path = os.environ.get("UI_LOG")
    if path:
        with open(path, "a") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "cmd": cmd, **kw}, ensure_ascii=False) + "\n")


BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def nodes():
    for _ in range(3):
        out = adb("exec-out", "uiautomator", "dump", "/dev/tty", check=False)
        xml = out[out.find("<?xml"):out.rfind("</hierarchy>") + len("</hierarchy>")] if "<?xml" in out else ""
        if xml:
            break
        time.sleep(1)
    else:
        return []
    res = []
    for n in ET.fromstring(xml).iter("node"):
        # hint - подсказка пустого поля (Flutter: hintText), иначе пустое поле без подписи.
        label = next((v for v in (n.get(k, "").strip() for k in ("text", "content-desc", "hint")) if v), "")
        m = BOUNDS.match(n.get("bounds", ""))
        if not m:
            continue
        x0, y0, x1, y1 = map(int, m.groups())
        rid = n.get("resource-id", "")  # у нативных вида пакет:id/имя - не идентификатор приложения на Flutter
        res.append({"id": "" if ":" in rid else rid, "label": label.replace("\n", " / "), "cls": n.get("class", "").split(".")[-1],
                    "click": n.get("clickable") == "true", "focused": n.get("focused") == "true",
                    "checked": (n.get("checked") == "true") if n.get("checkable") == "true" else None,
                    "x": (x0 + x1) // 2, "y": (y0 + y1) // 2, "w": x1 - x0, "h": y1 - y0,
                    "x0": x0, "y0": y0, "x1": x1, "y1": y1})
    return res


def find(text, exact=False):
    t = text.lower()
    return [n for n in nodes() if n["id"].lower() == t
            or (n["label"] and ((n["label"].lower() == t) if exact else (t in n["label"].lower())))]


def fmt(i, n):
    state = "" if n["checked"] is None else (" вкл" if n["checked"] else " выкл")
    ident = f" | id={n['id']}" if n["id"] else ""
    return f"{i} | {n['label'][:90]} | {n['cls']}{state} | {'клик' if n['click'] else ''} | {n['x']},{n['y']}{ident}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--json", action="store_true", help="dump: JSON {w, h, nodes: [label, cls, click, x0, y0, x1, y1]}")
    ap.add_argument("--nth", type=int, default=0)
    ap.add_argument("--exact", action="store_true")
    ap.add_argument("--timeout", type=float, help="wait: 20 с, tap: 5 с")
    ap.add_argument("--gone", action="store_true")
    ap.add_argument("--dist", type=float, default=0.5)
    ap.add_argument("--clear", action="store_true", help="type: очистить поле перед вводом (ADBKeyBoard)")
    a = ap.parse_args()
    c = a.cmd

    if c == "dump":
        every = nodes()
        ns = every if a.all else [n for n in every if n["label"] or n["click"] or n["id"]]
        if a.json:  # для сверщика (verify.py): размер экрана - по корневому узлу, узлы с границами
            keys = ("label", "cls", "click", "x0", "y0", "x1", "y1")
            print(json.dumps({"w": every[0]["x1"] if every else 0, "h": every[0]["y1"] if every else 0,
                              "nodes": [{k: n[k] for k in keys} for n in ns]}, ensure_ascii=False))
        else:
            for i, n in enumerate(ns):
                print(fmt(i, n))
        log(c, n=len(ns))
    elif c == "find":
        ns = find(a.args[0], a.exact)
        for i, n in enumerate(ns):
            print(fmt(i, n))
        log(c, text=a.args[0], found=len(ns))
        sys.exit(0 if ns else 1)
    elif c == "tap":
        t0, limit = time.time(), 5 if a.timeout is None else a.timeout
        while len(ns := find(a.args[0], a.exact)) <= a.nth and time.time() - t0 < limit:
            time.sleep(0.5)
        if len(ns) <= a.nth:
            log(c, text=a.args[0], ok=False, found=len(ns))
            sys.exit(f"не найдено: {a.args[0]!r} (найдено {len(ns)})")
        n = ns[a.nth]
        adb("shell", "input", "tap", str(n["x"]), str(n["y"]))
        log(c, text=a.args[0], ok=True, label=n["label"], x=n["x"], y=n["y"])
        print(fmt(a.nth, n))
    elif c == "tapxy":
        adb("shell", "input", "tap", a.args[0], a.args[1])
        log(c, x=a.args[0], y=a.args[1])
    elif c == "type":
        text = a.args[0]
        ime = adb("shell", "settings", "get", "secure", "default_input_method").strip()
        if "adbkeyboard" in ime:
            if a.clear:
                adb("shell", "am", "broadcast", "-a", "ADB_CLEAR_TEXT")
            b64 = base64.b64encode(text.encode()).decode()
            adb("shell", "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", b64)
        elif text.isascii():
            # аргументы adb shell разбирает shell устройства
            adb("shell", "input", "text", shlex.quote(text.replace(" ", "%s")))
        else:
            sys.exit("кириллица: нужна клавиатура ADBKeyBoard (ime set com.android.adbkeyboard/.AdbIME)")
        log(c, text=text, ime=ime)
    elif c == "key":
        adb("shell", "input", "keyevent", "KEYCODE_" + a.args[0].upper())
        log(c, key=a.args[0])
    elif c == "swipe":
        out = adb("shell", "wm", "size")
        size = re.search(r"Override size: (\d+)x(\d+)", out) or re.search(r"(\d+)x(\d+)", out)
        w, h = int(size.group(1)), int(size.group(2))
        d = int(h * a.dist / 2)
        y0, y1 = (h // 2 + d, h // 2 - d) if a.args[0] == "up" else (h // 2 - d, h // 2 + d)
        adb("shell", "input", "swipe", str(w // 2), str(y0), str(w // 2), str(y1), "300")
        log(c, dir=a.args[0])
    elif c == "wait":
        a.timeout = 20 if a.timeout is None else a.timeout
        t0 = time.time()
        while time.time() - t0 < a.timeout:
            present = bool(find(a.args[0], a.exact))
            if present != a.gone:
                log(c, text=a.args[0], gone=a.gone, ok=True, sec=round(time.time() - t0, 1))
                print(f"ok за {time.time() - t0:.1f} с")
                return
            time.sleep(0.5)
        log(c, text=a.args[0], gone=a.gone, ok=False, sec=a.timeout)
        sys.exit(f"таймаут {a.timeout} с: {a.args[0]!r}")
    elif c == "shot":
        data = adb("exec-out", "screencap", "-p", binary=True)
        open(a.args[0], "wb").write(data)
        log(c, file=a.args[0], bytes=len(data))
        print(a.args[0])
    elif c == "screen":
        out = adb("shell", "dumpsys", "activity", "activities")
        m = re.search(r"topResumedActivity=\S+ \S+ (\S+)", out)
        print(m.group(1) if m else "?")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
