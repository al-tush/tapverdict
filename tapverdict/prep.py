#!/usr/bin/env python3
"""Подготовка состояния приложения по разделу «## Подготовка» задания агента - без модели.

Раздел - строки-команды в блоке ``` (без блока - весь раздел); пустые строки и # пропускаются:
  installed                 пакет стоит (pm path); подразумевается всегда
  grant <разрешение>        pm grant до запуска: camera, notifications, location
  deny <разрешение>         отказ без системного запроса (pm revoke + флаг user-fixed)
  network on|off            Wi-Fi и мобильные данные эмулятора
  font_scale <число>        системный масштаб шрифта
  остальные команды - из плагинов адаптера
Порядок фиксированный: installed → grant/deny → запуск с нуля → шаги плагинов after_launch →
оверлеи → шаги плагинов after_overlays → главная.
Оверлей поверх главной (config.overlays) закрывается своей клавишей и только по признаку: лишний BACK на
главной снимает корневой маршрут (белый экран).

  prep.py <задание.md> [--dry]      (под emu_session.sh run: нужен ANDROID_SERIAL)
  prep.py --item "<команда>"        один шаг перед пунктом, приложение не перезапускается
  prep.py --restore                 вернуть сеть, шрифт и то, что меняли шаги адаптера
Вывод - строка на действие, последняя «prep ok» или «prep FAIL: …» (rc 1).
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tapverdict import budget, config, plugins, ui  # noqa: E402
from tapverdict.plugins import REG  # noqa: E402

PERMS = {
    "camera": ["android.permission.CAMERA"],
    "notifications": ["android.permission.POST_NOTIFICATIONS"],
    "location": ["android.permission.ACCESS_FINE_LOCATION", "android.permission.ACCESS_COARSE_LOCATION"],
}
class Fail(Exception):
    pass


class Anomaly(Fail):
    """Среда или обвязка, а не приложение: ожидание не завершилось за предел. Печатается «prep FAIL: anomaly: …», обвязка
    агента помечает такой пункт «аномалия среды» (вердикта по приложению нет)."""


FONT_RE = re.compile(r"\d(\.\d+)?$")


def parse_line(line):
    """(команда, аргументы) по строке подготовки; Fail - не разобрана."""
    parts = line.split()
    op, args = parts[0], parts[1:]
    if op == "installed" and not args:
        pass
    elif op in ("grant", "deny") and len(args) == 1 and args[0] in PERMS:
        pass
    elif op == "network" and args in (["on"], ["off"]):
        pass
    elif op == "font_scale" and len(args) == 1 and FONT_RE.match(args[0]):
        pass
    elif op in REG.preps and (parsed := REG.preps[op].parse(args)) is not None:
        args = parsed
    else:
        raise Fail(f"не разобрана строка подготовки: {line!r}")
    return op, args


def parse(path):
    text = Path(path).read_text()
    m = re.search(r"^## Подготовка\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        raise Fail("в задании нет раздела «## Подготовка»")
    body = m.group(1)
    block = re.search(r"^```[^\n]*\n(.*?)^```", body, re.M | re.S)  # команды - в блоке кода, вокруг - пояснения
    cmds = []
    for raw in (block.group(1) if block else body).splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        cmds.append(parse_line(line))
    return cmds


def say(msg):
    print(msg, flush=True)


# Дамп дерева - 3-4 с; держим последний до следующего действия, чтобы ожидание и тап шли по одному дампу.
_snap = None


def snap(fresh=False):
    global _snap
    if fresh or _snap is None:
        _snap = ui.nodes()
    return _snap


def find(text, exact=False):
    t = text.lower()
    return [n for n in snap() if n["label"] and ((n["label"].lower() == t) if exact else (t in n["label"].lower()))]


def act(*args):
    global _snap
    _snap = None
    ui.adb("shell", "input", *args)


def sh(*args):
    return ui.adb("shell", *args, check=False).strip()


def wait_any(texts, timeout=30, exact=False):
    """Первый из текстов, появившийся на экране; None - таймаут."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        labels = [n["label"].lower() for n in snap(fresh=True) if n["label"]]
        for t in texts:
            tl = t.lower()
            if any((lb == tl) if exact else (tl in lb) for lb in labels):
                return t
        time.sleep(0.7)
    return None


def directives():
    """Директивы текущего пункта (agent.py кладёт их в TAPVERDICT_DIRECTIVES): бюджеты, Abort, Capture."""
    try:
        return json.loads(os.environ.get("TAPVERDICT_DIRECTIVES") or "{}")
    except ValueError:
        return {}


def _evidence_parts(since):
    return {"shot": lambda: ui.adb("exec-out", "screencap", "-p", binary=True),
            "dump": lambda: json.dumps({"nodes": ui.nodes()}, ensure_ascii=False),
            "log": lambda: ui.adb("logcat", "-d", "-v", "threadtime", "-T", since, "-s", "flutter", check=False)}


def wait_until(cond, what, abort, key="settle"):
    """Ждать состояния cond() (истинное значение возвращается) с бюджетом `key` из директив пункта и пределом abort (секунд; «Abort:»
    задания заменяет значение адаптера). Бюджет превышен - набор доказательств (снимок, дамп, лог с начала ожидания) и строка
    «BUDGET {json}» для verify.py; ожидание продолжается. Предел вышел - Anomaly (не дефект приложения). Ключ бюджета: settle или
    «request <METHOD> <путь>» (бюджет с шаблоном, например `request * /api/*/cart`, подходит к конкретному запросу). Предел вышел без
    набора доказательств (бюджета нет или в нём нет capture) - набор снимается всё равно: отказ без состояния для разбора бесполезен."""
    d = directives()
    b = budget.find_budget(d.get("budgets") or {}, key)
    bkey = b["key"] if b else key
    limit = d.get("abort", abort)
    since = sh("date", "+%m-%d %H:%M:%S.000")
    evidence = {}

    def take(elapsed, suffix, meta):
        if not os.environ.get("TAPVERDICT_EVIDENCE"):
            return
        name = f"{os.environ.get('EMU_STEP') or 'prep'}_{re.sub(r'[^A-Za-z0-9]+', '_', key)}{suffix}"
        path = budget.Evidence(os.environ["TAPVERDICT_EVIDENCE"]).capture(
            name, _evidence_parts(since), d.get("capture") or budget.PARTS,
            {**meta, "at": round(elapsed, 2), "what": what, "device_since": since})
        evidence["path"] = os.path.join("evidence", path.name) if path else "лимит наборов исчерпан"

    def over(elapsed):
        if b and "capture" in b["actions"]:
            take(elapsed, "", {"budget": bkey, "limit": b["limit"]})

    w = budget.wait_until(cond, what, limit, b["limit"] if b else None, over, clock=time.monotonic, sleep=time.sleep)
    if not w.ok and "path" not in evidence:
        take(w.elapsed, "_abort", {"abort": limit})
    if w.exceeded or not w.ok:
        say("BUDGET " + json.dumps(w.record(budget=bkey, limit=b["limit"] if b else None, flow=b["flow"] if b else None,
                                            evidence=evidence.get("path")), ensure_ascii=False))
    if not w.ok:
        raise Anomaly(f"anomaly: {what}: за {w.elapsed:.1f} с (предел {limit:g} с) состояние не наступило")
    return w


def tap(text, exact=False, nth=0):
    ns = find(text, exact)
    if len(ns) <= nth:
        raise Fail(f"не найдено на экране: {text!r}")
    n = ns[nth]
    act("tap", str(n["x"]), str(n["y"]))
    ui.log("tap", text=text, ok=True, label=n["label"], x=n["x"], y=n["y"], by="prep")
    time.sleep(1.2)


def key(k):
    act("keyevent", "KEYCODE_" + k)
    ui.log("key", key=k, by="prep")
    time.sleep(1.2)


def top_activity():
    m = re.search(r"topResumedActivity=\S+ \S+ (\S+)", sh("dumpsys", "activity", "activities"))
    return m.group(1) if m else ""


def type_text(text):
    ime = sh("settings", "get", "secure", "default_input_method")
    if "adbkeyboard" not in ime and not text.isascii():
        raise Fail("кириллица: нужна клавиатура ADBKeyBoard")
    if "adbkeyboard" in ime:
        import base64
        global _snap
        _snap = None
        ui.adb("shell", "am", "broadcast", "-a", "ADB_CLEAR_TEXT")
        ui.adb("shell", "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", base64.b64encode(text.encode()).decode())
    else:
        act("text", text.replace(" ", "%s"))
    ui.log("type", text=text, by="prep")
    time.sleep(1.5)


def home():
    return config.load().home_text


def settle(timeout=90):
    """Ждать, пока приложение придёт на главную, оверлей или стартовый экран плагина. Системный запрос
    разрешения - сбой. 90 с: после холодного старта дерево uiautomator может быть пустым полминуты."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if "permissioncontroller" in top_activity():
            raise Fail("системный запрос разрешения - добавить grant/deny в подготовку")
        got = wait_any([*config.load().overlays, home(), *REG.ready_texts], timeout=2, exact=False)
        if got:
            return got
    raise Fail(f"за {timeout} с приложение не пришло на стартовый экран (верх: {top_activity()})")


def close_overlays():
    snap(fresh=True)  # оверлей может появиться через несколько секунд после главной
    for text, k in config.load().overlays.items():
        if find(text, exact=True):
            key(k)
            if wait_any([home()], timeout=8, exact=True) is None:
                raise Fail(f"после {k} по оверлею нет главной")
            say(f"оверлей «{text}» закрыт ({k})")


def state_file():
    """Что менялось на устройстве и подлежит возврату: переживает отдельные вызовы prep.py."""
    return Path(os.environ.get("ART") or "/tmp") / "restore.txt"


def remember(what):
    with state_file().open("a") as f:
        f.write(what + "\n")


def network(state):
    if state == "off":
        remember("network")
    for kind in ("wifi", "data"):
        sh("svc", kind, "disable" if state == "off" else "enable")
    time.sleep(3 if state == "off" else 6)
    say(f"network {state}")


def font_scale(value):
    if value != "1.0":
        remember("font_scale")
    sh("settings", "put", "system", "font_scale", value)
    time.sleep(2)
    say(f"font_scale {value}")


def restore():
    f = state_file()
    changed = set(f.read_text().split()) if f.is_file() else set()
    if "network" in changed:
        network("on")
    if "font_scale" in changed:
        font_scale("1.0")
    for fn in REG.restores:
        fn(sys.modules[__name__])
    f.unlink(missing_ok=True)


def apply_device(op, args):
    """Шаги ядра, одинаковые в подготовке прогона и пункта; True - команда обработана."""
    if op in ("grant", "deny"):
        for p in PERMS[args[0]]:
            pkg = config.load().package
            if op == "grant":
                sh("pm", "grant", pkg, p)
            else:
                sh("pm", "revoke", pkg, p)
                sh("pm", "set-permission-flags", pkg, p, "user-set", "user-fixed")
        say(f"{op} {args[0]}")
    elif op == "network":
        network(args[0])
    elif op == "font_scale":
        font_scale(args[0])
    else:
        return op == "installed"
    return True


def run_item(op, args):
    if apply_device(op, args):
        return
    plug = REG.preps[op]
    if plug.stage == "after_overlays":
        # как в подготовке прогона: после холодного старта дерево UI бывает пустым десятки секунд
        settle()
        close_overlays()
    plug.run(sys.modules[__name__], args if plug.stage == "after_launch" else [args])


def run(cmds):
    pkg = config.load().package
    h = sys.modules[__name__]
    if not sh("pm", "path", pkg):
        raise Fail(f"{pkg} не установлен")
    ver = re.search(r"versionName=(\S+)", sh("dumpsys", "package", pkg))
    say(f"installed: {pkg} {ver.group(1) if ver else '?'}")
    for op, args in cmds:
        if op in ("grant", "deny"):
            apply_device(op, args)
    sh("am", "force-stop", pkg)
    sh("am", "start", "-n", f"{pkg}/{config.load().activity}")
    say(f"запуск: {settle()}")
    for op, args in cmds:
        if op in ("network", "font_scale"):
            apply_device(op, args)
    for op, args in cmds:
        if op in REG.preps and REG.preps[op].stage == "after_launch":
            REG.preps[op].run(h, args)
    close_overlays()
    for op, plug in REG.preps.items():
        batch = [a for o, a in cmds if o == op]
        if plug.stage == "after_overlays" and batch:
            plug.run(h, batch)
    if not find(home(), exact=True):
        raise Fail("в конце подготовки приложение не на главной")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    plugins.load()
    try:
        if sys.argv[1] == "--restore":
            restore()
            return
        if sys.argv[1] == "--item":
            run_item(*parse_line(sys.argv[2]))
            say("prep ok")
            return
        cmds = parse(sys.argv[1])
        if "--dry" in sys.argv:
            for op, args in cmds:
                print(op, *args)
            return
        t0 = time.time()
        run(cmds)
        say(f"prep ok за {time.time() - t0:.0f} с")
    except Fail as e:
        say(f"prep FAIL: {e}")
        sys.exit(1)
    except subprocess.TimeoutExpired as e:
        say(f"prep FAIL: таймаут {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
