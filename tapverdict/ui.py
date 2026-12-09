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
  ui.py fill --field <поле> --value <текст> [--index N] [--expect <как должно отобразиться>] [--mode ime|keys] [--operator]
                                   ввод в поле с проверкой: поле - узел EditText по тексту/подписи/hint (без угадывания:
                                   ноль или несколько - отказ), тап, очистка, ввод, дамп и чтение значения поля. Последняя
                                   строка вывода «FILL {json}». Код 0 - значение совпало, 1 - не совпало или не введено,
                                   2 - не введено вообще (поле не найдено, секретное поле, нет ADBKeyBoard для не-ASCII)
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
                    # сырые атрибуты - для fill: значение поля (text) отдельно от подсказки и подписи
                    "text": n.get("text", "").strip(), "desc": n.get("content-desc", "").strip(), "hint": n.get("hint", "").strip(),
                    "pw": n.get("password") == "true",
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


# поля, куда обвязка не вводит значения из текста задания: пароль и платёжные данные (значение от оператора - можно)
SECRET_RE = re.compile(r"парол|password|passwd|cvv|cvc|номер карты|card ?number|пин-?код|\bpin\b", re.I)
# Пауза до чтения значения не нужна: uiautomator dump сам ждёт тишины UI (1 с без событий, до 10 с) - маска и дебаунс
# успевают; запоздавшее значение ловит повторное чтение. Замер на МП: дамп сразу после ввода 2-6 с.
FILL_SETTLE = 0.0
# Паузы ввода - имитация человека, а не подстройка под скорость приложения. Ультрабыстрый ввод - стресс-проверка приложения,
# это отдельная задача, не режим по умолчанию.
TAP_FOCUS = 0.3        # с между тапом по полю и началом ввода (на устройстве)
KEY_PAUSE = 0.15       # с между символами в режиме «клавиши»
REREAD_PAUSE = 1.0     # с, взгляд на результат перед повторным чтением значения


def _is_edit(n):
    return n["cls"].endswith("EditText")


def _names(n):
    return [x for x in (n["text"], n["desc"], n["hint"]) if x]


def pick_field(ns, field, index=None):
    """(узел, None) или (None, причина): одно поле EditText. index (с 1) - N-й EditText сверху вниз, нужен полям без
    подписи (на API 34 Flutter не отдаёт ни text, ни hint пустого поля); иначе по тексту, подписи или hint - сначала точное
    совпадение, потом подстрока; несколько - отказ (ввод в угаданное поле хуже отказа)."""
    t = field.casefold()
    eds = [n for n in ns if _is_edit(n)]
    if index:
        eds.sort(key=lambda n: (n["y0"], n["x0"]))
        if index > len(eds):
            return None, f"поле №{index}: на экране полей EditText {len(eds)}"
        return eds[index - 1], None
    exact = [n for n in eds if n["id"].casefold() == t or any(x.casefold() == t for x in _names(n))]
    part = [n for n in eds if any(t in x.casefold() for x in _names(n))]
    for group in (exact, part):
        if len(group) == 1:
            return group[0], None
        if len(group) > 1:
            return None, f"неоднозначно: полей по {field!r} - {len(group)} ({'; '.join((_names(n) or ['?'])[0][:30] for n in group)})"
    shown = "; ".join(f"№{i}={(_names(n) or ['<без подписи>'])[0][:30]!r}"
                      for i, n in enumerate(sorted(eds, key=lambda n: (n["y0"], n["x0"])), 1)) or "нет полей EditText"
    return None, f"поле не найдено: {field!r}; поля на экране: {shown} (поле без подписи задаётся номером: «поле №N»)"


def field_value(n):
    """Введённое значение: сырой text. Подсказка, показанная как текст пустого поля, значением не считается."""
    return "" if n["text"] and n["text"] == n["hint"] else n["text"]


def relocate(ns, n0):
    """То же поле после ввода: EditText, в чьи границы попадает центр прежнего; иначе единственный EditText в фокусе."""
    hit = [n for n in ns if _is_edit(n) and n["x0"] <= n0["x"] <= n["x1"] and n["y0"] <= n0["y"] <= n["y1"]]
    if len(hit) > 1:
        hit = [n for n in hit if n["focused"]] or hit
    if hit:
        return hit[0]
    focused = [n for n in ns if _is_edit(n) and n["focused"]]
    return focused[0] if len(focused) == 1 else None


def _type_chunk(text):
    adb("shell", "input", "text", shlex.quote(text.replace(" ", "%s")))


def fill(field, value, expect=None, mode="ime", operator=False, settle=None, retries=1, index=None):
    """Ввод значения в поле и проверка по дампу. Возврат dict: status ok | mismatch | empty (введено, но не то / ничего)
    | no_field | forbidden | no_ime | bad_value (не введено вообще), field, value, expect, asserted (ожидание задано явно),
    actual, how (adbkeyboard | input text | keys), tries, msg."""
    settle = FILL_SETTLE if settle is None else settle
    res = {"status": "no_field", "field": field, "value": value, "expect": value if expect is None else expect,
           "asserted": expect is not None, "actual": None, "how": None, "tries": 0, "msg": ""}
    if mode == "keys" and not value.isascii():
        return {**res, "status": "bad_value", "msg": "способ «клавиши» вводит только ASCII"}
    ns = nodes()
    n, why = pick_field(ns, field, index)
    if n is None:
        return {**res, "msg": why}
    if not operator and (n["pw"] or any(SECRET_RE.search(x) for x in [*_names(n), n["id"]])):
        return {**res, "status": "forbidden", "msg": "секретное поле (пароль, платёжные данные): значение из задания не вводится"}
    ime = adb("shell", "settings", "get", "secure", "default_input_method").strip()
    kb = "adbkeyboard" in ime
    if mode == "keys":
        res["how"] = "keys"
    elif kb:
        res["how"] = "adbkeyboard"
    elif value.isascii():
        res["how"] = "input text"
    else:
        return {**res, "status": "no_ime", "msg": "не-ASCII: нужна клавиатура ADBKeyBoard (ime set com.android.adbkeyboard/.AdbIME)"}
    before = field_value(n)
    b64 = base64.b64encode(value.encode()).decode()
    for attempt in range(1, retries + 2):
        res["tries"] = attempt
        # тап, очистка и ввод - одним вызовом adb shell: меньше кругов по adb и пауза между ними на устройстве, а не в питоне
        cur = before if attempt == 1 else (res["actual"] or "")
        cmd = [f"input tap {n['x']} {n['y']}", f"sleep {TAP_FOCUS}"]
        if res["how"] == "adbkeyboard":
            if cur or attempt > 1:   # пустое поле очищать нечем: -0.5 с, и одной причиной сбоя меньше
                cmd.append("am broadcast -a ADB_CLEAR_TEXT")
            cmd.append(f"am broadcast -a ADB_INPUT_B64 --es msg {b64}")
        else:
            if cur:
                cmd.append("input keyevent KEYCODE_MOVE_END")
                cmd += ["input keyevent " + " ".join(["KEYCODE_DEL"] * min(40, len(cur) - i)) for i in range(0, len(cur), 40)]
            if res["how"] == "input text":
                cmd.append("input text " + shlex.quote(value.replace(" ", "%s")))
            else:
                cmd += [f"input text {shlex.quote(ch.replace(' ', '%s'))}; sleep {KEY_PAUSE}" for ch in value]
        adb("shell", "; ".join(cmd))
        time.sleep(settle)
        # значение читается после применения маски; при расхождении - ещё одно чтение (дебаунс, запаздывание дерева)
        for look in range(2):
            after = relocate(nodes(), n)
            res["actual"] = None if after is None else field_value(after)
            if res["actual"] == res["expect"]:
                break
            if look == 0:
                time.sleep(REREAD_PAUSE)
        if res["actual"] == res["expect"]:
            res["status"] = "ok"
            break
        res["status"] = "empty" if not res["actual"] or res["actual"] == before else "mismatch"
        res["msg"] = f"в поле {res['actual']!r}, ожидалось {res['expect']!r}"
        if res["status"] == "mismatch":
            break   # поле не пустое, но другое (маска, обрезка, ошибка приложения): повтор ввода даст то же
    log("fill", field=field, value=value, expect=res["expect"], actual=res["actual"], status=res["status"],
        how=res["how"], tries=res["tries"], operator=operator)
    return res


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
    ap.add_argument("--field", help="fill: поле (текст, подпись или hint)")
    ap.add_argument("--value", help="fill: вводимое значение")
    ap.add_argument("--expect", help="fill: как значение должно отобразиться (маска, обрезка); по умолчанию - как введено")
    ap.add_argument("--mode", choices=["ime", "keys"], default="ime", help="fill: ime - строкой, keys - по символу (ячейки кода)")
    ap.add_argument("--index", type=int, help="fill: N-й (с 1) EditText сверху вниз - для поля без подписи")
    ap.add_argument("--operator", action="store_true", help="fill: значение от оператора (секретные признаки поля не проверяются)")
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
    elif c == "fill":
        if a.field is None or a.value is None:
            sys.exit("fill: нужны --field и --value")
        r = fill(a.field, a.value, a.expect, a.mode, a.operator, index=a.index)
        shown = {"ok": "совпало", "mismatch": "НЕ совпало", "empty": "не введено"}.get(r["status"], "не введено: " + r["status"])
        print(f"fill {a.field!r}: {shown}" + (f" ({r['msg']})" if r["msg"] else "")
              + (f"; способ {r['how']}, попыток {r['tries']}" if r["how"] else ""))
        print("FILL " + json.dumps(r, ensure_ascii=False))
        sys.exit({"ok": 0, "mismatch": 1, "empty": 1}.get(r["status"], 2))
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
