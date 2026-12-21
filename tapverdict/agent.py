#!/usr/bin/env python3
"""Локальный агент проверки приложения на эмуляторе.

По файлу задания (tasks/*.md) агент на модели ollama исполняет пункты сам.
Каждый пункт - отдельный эпизод с чистым контекстом: системный промпт + раздел «Общее» +
текст пункта. Истории прошлых пунктов модель не видит; память - журнал $ART/journal.txt
и шаги этого прогона. Инструменты - скрипты ядра и действия плагинов (вызов = один
скрипт, в модель уходит сводка до 1500 символов). Картинки в контекст агента не идут:
вопрос по виду экрана задаёт инструмент look модели-глазу, в ответ - yes/no и путь снимка.

Вердикт пункта модель отдаёт инструментом verdict со ссылками на шаги («3.2»). Обвязка
проверяет, что шаги есть в этом эпизоде; без ссылок вердикт помечается «без доказательств».
Отчёт собирает обвязка из механического журнала шагов, не модель.

Итог пункта выносит verify.py, не агент («правила + повтор»): после эпизода
обвязка сверяет его правилами; пункт не решён - эпизод повторяется (--retries, эпизоды «5-2», «5-3»).
look - только вопросы из текста пункта (look: «…»), отвечают два глаза (--eye, --eye2), ответ yes/no
засчитывается при совпадении, иначе «?». Снимки шагов копируются в runs/<время>/shots/. В конце -
verify.md и пакет аудита audit.md (audit.py: снимки, описание кейса, выжимка модели).

  agent.py --task <задание.md> [--model <модель>] [--eye <модель>] [--eye2 <модель>]
               [--items 1,2] [--build | --apk <путь>] [--max-turns 14] [--retries 2] [--video] [--keep-session] [--operator [--operator-timeout 300]] [--dry]

До пунктов, без модели: --build (app.sh build, сбой сборки - прогон не начинается) или
--apk - установка; затем сверка строки лога «Build commit:» с хешем дерева приложения (tree_hash_cmd) -
не совпало - прогон не начинается; затем prep.py по разделу «## Подготовка» задания.

Команды без «ui» в этой строке - шаги подготовки (prep.py --item: network, font_scale, шаги плагинов);
перед каждым эпизодом и в конце прогона изменённое ими возвращается (prep.py --restore).
Строка пункта «Подготовка пункта: ui tap «<текст>» [→ push <Экран>]; ui key <KEY> …» - обвязка исполняет её
после сброса, до модели (модель строку не видит, видит итог). «→ push <Экран>» - ожидаемый переход по логу;
нет его после 2 попыток - эпизод blocked (обвязка). Шаги пишутся как ui с args.by = «обвязка» (nav для verify.py).
Ввод текста - строки пункта «Ввод: «значение» → «поле»[, поле №N][, ожидается «как отобразится»][, способ: клавиши]»
(модель видит их в тексте пункта) и «Ввод: от оператора «подсказка» → «поле»». Модель получает инструмент fill только в пункте
с такими строками; параметр entry - одна из них (enum), своё значение и поле она не вписывает. Обвязка (ui.py fill) находит
поле EditText (подписи у пустого поля Flutter на API 34 нет - тогда «поле №N»: N-й EditText сверху вниз), нажимает, очищает,
вводит (ADBKeyBoard; ASCII без неё - input text; «способ: клавиши» - по символу для ячеек кода), снимает дамп и возвращает
фактическое значение. Шаг fill: args {entry, field, value, by: «модель», source: «оператор» для кода}, extra.fill - {status:
ok|mismatch|empty|no_field|forbidden|no_ime|bad_value, actual, expect, asserted, how, tries}. Пароль и платёжные поля из текста
задания не вводятся. «Подготовка пункта: ui fill «…» → «…»» - тот же ввод до модели (by «обвязка»). Строка «от оператора»:
обвязка кладёт запрос в runs/<время>/operator/<шаг>.request.json, печатает «ЖДУ ОПЕРАТОРА» и ждёт файл <шаг>.answer (до
--operator-timeout с); без флага --operator такой пункт не начинается. До эпизодов (preflight) пункт с не-ASCII значением
при невыбранной ADBKeyBoard, с неразобранной строкой «Ввод:» или с оператором без --operator получает результат «не выполнено
агентом» (check «обвязка») без эпизодов и повторов.
--dry - без эмулятора и модели: разобрать задание и напечатать эпизоды (проверка формата).
Вывод: <runs_dir>/<время>/steps.jsonl, verdicts.jsonl, report.md. Запуск вне песочницы (adb, ollama).
"""
import argparse
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
CORE = HERE.parent
EMU = CORE / "emu"
sys.path.insert(0, str(CORE))
from tapverdict import budget, config, plugins, verify, video  # noqa: E402
from tapverdict.ollama import CHAT as OLLAMA_CHAT, ask as ask_vlm, img_b64  # noqa: E402
from tapverdict.plugins import REG  # noqa: E402

OUT_LIMIT = 1500
MAX_CALLS_PER_TURN = 3
MAX_CALLS = 24
# потолок токенов на ход: ход с вызовом инструмента - 100-500 токенов; без потолка модель уходила в
# долгую пустую генерацию (пустой content)
NUM_PREDICT = 1024
MAX_EMPTY = 2  # пустых ответов подряд - эпизод прекращается (blocked обвязки, повтор пункта решает verify)
# признаки шага без исхода: pass/fail по такому шагу помечается «сомнительно»
PREP_RE = re.compile(r"ui (tap|key) «?([^»→]+?)»?\s*(?:→\s*push (\S+))?$")
WEAK = ("ОШИБКА", "таймаут")
# строка пункта «Ввод: «значение» → «поле»[, поле №N][, ожидается «…»][, способ: клавиши|ime]»; «от оператора «подсказка» → …»
INPUT_RE = re.compile(r"Ввод:\s*(?:(от оператора)\s+)?«([^»]*)»\s*→\s*«([^»]+)»(.*)")
INPUT_TAIL_RE = re.compile(r"\s*,\s*(?:поле №(\d+)|ожидается «([^»]*)»|способ:\s*(клавиши|ime))")
FILL_ADB = "ui fill "


def parse_input(line):
    """Запись ввода по строке «Ввод: …» или команде подготовки («ui fill …» без префикса) или None (не разобрана)."""
    m = INPUT_RE.fullmatch(line.strip())
    if not m:
        return None
    e = {"key": line.strip()[len("Ввод:"):].strip(), "operator": bool(m.group(1)), "field": m.group(3).strip(),
         "value": None if m.group(1) else m.group(2), "prompt": m.group(2) if m.group(1) else None,
         "index": None, "expect": None, "mode": "ime"}
    if not e["operator"] and not e["value"]:
        return None
    tail, pos = m.group(4), 0
    while tail[pos:].strip():
        t = INPUT_TAIL_RE.match(tail, pos)
        if not t:
            return None
        if t.group(1):
            e["index"] = int(t.group(1))
        elif t.group(3):
            e["mode"] = {"клавиши": "keys", "ime": "ime"}[t.group(3)]
        else:
            e["expect"] = t.group(2)
        pos = t.end()
    return e
TEXT_VERDICT_RE = re.compile(r"^\W*verdict\W+(?:result\W+)?(pass|fail|blocked)\b", re.M | re.I)

SYSTEM = """Ты проверяешь мобильное приложение на Android-эмуляторе по одному пункту задания.
Действуешь только инструментами. Каждый вызов возвращает сводку с номером шага [шаг N.M].
Правила:
- Сначала подготовь состояние, затем выполни шаги пункта, затем проверь ожидание.
- Где мы и что произошло - screen (дамп/OCR), не look. look - только вопросы, написанные в пункте
  (look: «…»), дословно, в тот момент, к которому вопрос относится.
- Не выдумывай: вердикт опирается только на вывод инструментов. Нет данных - verdict blocked.
- Код приложения не меняй, ничего не устанавливай, данные приложения не стирай.
- Закончи пункт вызовом verdict: result pass|fail|blocked, evidence - номера шагов, которые
  доказывают вывод, note - 1-3 предложения по-русски: что ожидалось, что увидено.
- Если инструмент вернул ошибку дважды подряд одинаково - не повторяй, переходи к verdict blocked."""

TOOLS = [
    {"name": "screen", "description": "Текущее состояние экрана: верхнее окно, новые события приложения (переходы, запросы, ошибки). dump=true - элементы UI с текстом; ocr=true - текст экрана по снимку (дамп Flutter часто без текста).",
     "parameters": {"type": "object", "properties": {"dump": {"type": "boolean"}, "ocr": {"type": "boolean"}}}},
    {"name": "ui", "description": "Действие на экране по тексту элемента. action: tap (arg - текст элемента), wait (arg - текст, ждать появления), find (arg - текст), key (arg - BACK|ENTER|HOME), dump (без arg), swipe (arg - up|down). exact=true - подпись элемента должна совпасть целиком (иначе поиск по вхождению: «Очистить» найдёт и заголовок «Очистить корзину?»).",
     "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["tap", "wait", "find", "key", "dump", "swipe"]}, "arg": {"type": "string"}, "exact": {"type": "boolean"}}, "required": ["action"]}},
    {"name": "fill", "description": "Ввод текста в поле. entry - одна из записей «Ввод:» этого пункта (значение и поле берутся из неё, свои не придумывай). Обвязка найдёт поле, очистит, введёт и вернёт фактическое значение поля - сверь его с ожиданием пункта. Клавиатуры на экране нет: чтобы закрыть клавиатуру, BACK не нажимай (закроется экран); для отправки - ui key ENTER.",
     "parameters": {"type": "object", "properties": {"entry": {"type": "string"}}, "required": ["entry"]}},
    {"name": "log", "description": "Лог приложения с начала пункта: what=since - последние 25 событий (переходы, запросы), с arg - последние 25 строк лога, содержащих arg (обычный текст, не регулярка; несколько - через «, »; ищи короткую часть строки, например {example}); errors - ошибки и не-2xx; count - сколько раз встретились шаблоны (arg - через запятую).",
     "parameters": {"type": "object", "properties": {"what": {"type": "string", "enum": ["since", "errors", "count"]}, "arg": {"type": "string"}}, "required": ["what"]}},
    {"name": "look", "description": "Снять экран и задать модели-глазу вопрос да/нет из текста пункта. Ответ yes|no и путь снимка.",
     "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}},
    {"name": "verdict", "description": "Итог пункта. Завершает пункт.",
     "parameters": {"type": "object", "properties": {
         "result": {"type": "string", "enum": ["pass", "fail", "blocked"]},
         "evidence": {"type": "array", "items": {"type": "string"}},
         "note": {"type": "string"}}, "required": ["result", "evidence", "note"]}},
]


def all_tools():
    """Общие инструменты и действия плагинов в порядке показа модели."""
    out = json.loads(json.dumps(TOOLS))
    for t in out:
        if t["name"] == "log":
            t["description"] = t["description"].replace("{example}", config.load().log_example)
    for act in REG.actions.values():
        pos = next((i + 1 for i, t in enumerate(out) if t["name"] == act.after), len(out) - 1)
        out.insert(pos, act.schema)
    return out


def parse_task(path):
    """Разделы «## Общее» и «## Пункт <id>: <название>». Строка «Агент: не выполняет» - пропуск."""
    text = budget.canonical(Path(path).read_text())
    title = re.search(r"^# (.+)$", text, re.M).group(1).strip()
    common, common_dirs = "", {"budgets": {}, "errors": []}
    flows = budget.parse_flows(text)
    items = []
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        head, _, body = block.partition("\n")
        if head.startswith("Общее"):
            common, common_dirs = budget.split_text(body)
            common = common.strip()
        m = re.match(r"Пункт (\w+):\s*(.+)", head)
        if m:
            body, own = budget.split_text(body)
            dirs = budget.merge(common_dirs, own)
            # строка «Сверка:» - для verify.py, модели не показывается (вердикт и сверка независимы)
            prep = [c.strip() for x in body.splitlines() if x.startswith("Подготовка пункта:")
                    for c in x.split(":", 1)[1].split(";") if c.strip()]
            body = "\n".join(x for x in body.splitlines() if not x.startswith(("Сверка:", "Подготовка пункта:")))
            inputs, bad = [], []
            for x in body.splitlines():
                if x.startswith("Ввод:"):
                    (inputs.append(e) if (e := parse_input(x)) else bad.append(x.strip()))
            prep_inputs = []
            for c in prep:
                if c.startswith(FILL_ADB):
                    e = parse_input("Ввод: " + c[len(FILL_ADB):])
                    (prep_inputs.append(e) if e and not e["operator"] else bad.append(c))
            skip = re.search(r"^Агент:\s*не выполняет\s*[-—]?\s*(.*)$", body, re.M)
            items.append({"id": m.group(1), "name": m.group(2).strip(), "body": body.strip(),
                          "skip": skip.group(1).strip() if skip else None,
                          "looks": re.findall(r"look:\s*«([^»]+)»", body), "prep": prep,
                          "inputs": inputs, "prep_inputs": prep_inputs, "input_errors": bad,
                          "directives": dirs, "flows": flows, "directive_errors": budget.validate(dirs, flows)})
    return title, common, items


BROKEN_AFTER = 2  # столько одинаковых сбоев подготовки подряд - и пункты с тем же началом не запускаются


def note_prep(broken, cmds, failed):
    """Учесть подготовку эпизода: failed - начало списка cmds до несработавшего шага или None."""
    for i in range(len(cmds)):
        prefix = tuple(cmds[:i + 1])
        if prefix == failed:
            broken[prefix] = broken.get(prefix, 0) + 1
            return
        broken.pop(prefix, None)


def broken_prep(broken, cmds):
    """Начало подготовки пункта, которое заведомо не выполняется, или None."""
    return next((tuple(cmds[:i + 1]) for i in range(len(cmds))
                 if broken.get(tuple(cmds[:i + 1]), 0) >= BROKEN_AFTER), None)


class Runner:
    def __init__(self, a, out):
        self.a, self.out = a, out
        self.env = dict(os.environ, EMU_OWNER=a.owner, EMU_AGENT=a.model, EMU_RUN=out.name)
        self.steps = out / "steps.jsonl"
        self.ep, self.n = None, 0
        self.looks = []
        self.outs = {}
        self.setup = []  # строки «Сборка и подготовка» для отчёта
        self.last_nav = []
        self.entries = {}          # записи «Ввод:» текущего пункта: ключ - текст записи
        self.operator_missed = False
        self.anomaly = False       # подготовка пункта упала с «anomaly:» (среда, не приложение)
        self.evidence_dir = out / "evidence"   # наборы доказательств при превышении бюджета (budget.Evidence)
        # после шагов подготовки (prep.py) и действий плагинов на устройстве может остаться изменённое состояние: пока
        # их не было, prep.py --restore между эпизодами - пустой запуск (python + плагины, ~секунда)
        self.dirty = True

    def sh(self, args, timeout=180):
        self.env["EMU_STEP"] = f"{self.ep}.{self.n + 1}"  # шаг для stats/runs.jsonl (run_stats.py mark-run)
        try:
            r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout, env=self.env)
            return r.returncode, (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired:
            return 124, f"таймаут {timeout} с"

    def lib(self, script, *args, timeout=180):
        return self.sh([str((HERE if script.endswith(".py") else EMU) / script), *args], timeout)

    def keep_shots(self, sid, text):
        """Снимки из вывода шага - копия в runs/<время>/shots/ (во временном каталоге сессии
        снимок может перезаписаться следующим действием)."""
        kept = []
        for src in dict.fromkeys(re.findall(r"(/\S+\.png)", text)):
            if os.path.isfile(src):
                dst = self.out / "shots" / f"{sid}_{os.path.basename(src)}"
                dst.parent.mkdir(exist_ok=True)
                shutil.copyfile(src, dst)
                kept.append(str(dst.relative_to(self.out)))
                # дамп дерева UI того же экрана (<снимок>.ui.json) - рядом, для verify.py
                dump = src[:-4] + ".ui.json"
                if os.path.isfile(dump):
                    shutil.copyfile(dump, str(dst)[:-4] + ".ui.json")
        return kept

    def step(self, tool, args, rc, text, extra=None):
        self.n += 1
        sid = f"{self.ep}.{self.n}"
        rec = {"step": sid, "t": time.strftime("%H:%M:%S"), "tool": tool, "args": args, "rc": rc,
               "out": text[:4000], **(extra or {})}
        shots = self.keep_shots(sid, text)
        if shots:
            rec["shots"] = shots
        with self.steps.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.outs[sid] = (rc, text)
        return sid, f"[шаг {sid}] rc={rc}\n{text[:OUT_LIMIT]}"

    def nav_dump(self, sid):
        """Дерево UI экрана, открытого переходом ui-шага, - для verify.py (модели не показывается).
        Путь относительно каталога прогона или None; при сбое - один повтор."""
        rel = f"shots/{sid}_nav.ui.json"
        dst = (self.out / rel).resolve()
        dst.parent.mkdir(exist_ok=True)
        for attempt in range(2):
            if attempt:
                time.sleep(1)
            rc, _ = self.sh([str(EMU / "session.sh"), "run", "sh", "-c", f'ui.py dump --json > "{dst}"'], 60)
            if rc == 0 and dst.is_file() and '"label"' in dst.read_text():
                return rel
        if dst.is_file():
            dst.unlink()
        return None

    def nav_extra(self, mark):
        """Переходы по логу после действия с метки mark (nav) и дерево UI открытого экрана (nav_dump) - в журнал шага."""
        _, lg = self.lib("log.sh", "since", mark, "--all", "--grep", config.load().nav_grep, "--max", "10")
        nav = re.findall(config.load().nav_re, lg)
        self.last_nav = nav
        extra = {"nav": nav}
        if any(": push " in n for n in nav):
            dump = self.nav_dump(f"{self.ep}.{self.n + 1}")
            if dump:
                extra["nav_dump"] = dump
        return extra

    def ask_operator(self, e):
        """Значение от оператора (код из SMS): запрос-файл и ожидание файла-ответа. (ok, значение или причина)."""
        d = self.out / "operator"
        d.mkdir(exist_ok=True)
        stem, limit = f"{self.ep}_{self.n + 1}", getattr(self.a, "operator_timeout", 300)
        ans = d / f"{stem}.answer"
        (d / f"{stem}.request.json").write_text(json.dumps(
            {"step": f"{self.ep}.{self.n + 1}", "prompt": e["prompt"], "field": e["field"], "answer_file": str(ans),
             "timeout_s": limit}, ensure_ascii=False))
        print(f"ЖДУ ОПЕРАТОРА [{stem}]: {e['prompt']}. Ответ - в файл {ans} (echo КОД > файл), жду {limit} с", flush=True)
        t0 = time.time()
        while time.time() - t0 < limit:
            if ans.is_file():
                val = ans.read_text().strip()
                ans.unlink()
                if val:
                    return True, val
            time.sleep(1)
        return False, f"оператор не передал значение за {limit} с"

    def fill(self, args):
        """Инструмент fill: запись «Ввод:» пункта по entry (как у look - только из текста пункта)."""
        q = str(args.get("entry", "")).strip()
        keys = list(self.entries)
        hit = [k for k in keys if k.strip().lower() == q.lower()] or \
            [k for k in keys if q and (q.lower() in k.lower() or k.lower() in q.lower())]
        if not hit:
            return self.step("fill", {"entry": q}, 2, f"fill не выполнен: разрешены только записи пункта: {keys}" if keys
                             else "fill не выполнен: в пункте нет записей «Ввод:»")
        return self.do_fill(self.entries[hit[0]], "модель")

    def do_fill(self, e, by):
        """Ввод по записи: значение из записи или от оператора, ui.py fill, шаг fill с фактическим значением поля."""
        value, src = e["value"], None
        if e["operator"]:
            ok, got = self.ask_operator(e)
            if not ok:
                self.operator_missed = True
                return self.step("fill", {"entry": e["key"], "field": e["field"], "by": by, "source": "оператор"}, 3, got)
            value, src = got, "оператор"
        argv = ["fill", f"--field={e['field']}", f"--value={value}", f"--mode={e['mode']}"]
        if e["index"]:
            argv.append(f"--index={e['index']}")
        if e["expect"] is not None:
            argv.append(f"--expect={e['expect']}")
        if e["operator"]:
            argv.append("--operator")
        rc, out = self.lib("session.sh", "run", "ui.py", *argv, timeout=120)
        m = re.search(r"^FILL (\{.*\})$", out, re.M)
        try:
            info = json.loads(m.group(1)) if m else {"status": "no_output"}
        except json.JSONDecodeError:
            info = {"status": "no_output"}
        text = re.sub(r"^FILL .*$", "", out, flags=re.M).strip()
        if info.get("actual") is not None:
            text += f"\nзначение в поле: «{info['actual']}»"
        # ни метки лога, ни nav: переходы читает verify только из шагов ui; время на маску и дебаунс - в ожидании дампа ui.py
        args = {"entry": e["key"], "field": e["field"], "value": value, "by": by, **({"source": src} if src else {})}
        return self.step("fill", args, rc, text, {"fill": info})

    def call(self, name, args):
        if name == "fill":
            return self.fill(args)
        if name == "screen":
            opts = (["--dump", "--max", "30"] if args.get("dump") else []) + (["--ocr"] if args.get("ocr") else [])
            rc, out = self.lib("screen.sh", f"ep{self.ep}", *opts)
        elif name == "ui":
            act = args.get("action", "dump")
            rest = [args["arg"]] if args.get("arg") else []
            if args.get("exact") and act in ("tap", "wait", "find"):
                rest.append("--exact")
            mark = f"ui{self.ep}_{self.n + 1}"
            if act in ("tap", "key"):
                self.lib("log.sh", "mark", mark)
            rc, out = self.lib("session.sh", "run", "ui.py", act, *rest, timeout=60)
            if act == "dump":
                out = "\n".join(out.splitlines()[:30])
            if act in ("tap", "key"):
                # переходы после действия - в журнал шагов для verify.py, модели не показываются
                time.sleep(1.5)
                return self.step(name, args, rc, out, self.nav_extra(mark))
        elif name == "log":
            what, mark = args.get("what", "since"), f"ep{self.ep}"
            rest = {"since": [mark, "--max", "25"], "errors": ["--since", mark],
                    "count": [args.get("arg", ""), "--since", mark]}.get(what, [mark])
            subs = log_substrings(args.get("arg")) if what == "since" else []
            if subs:
                rest += ["--grep", "|".join(ere_escape(x) for x in subs)]
            rc, out = self.lib("log.sh", what, *rest)
            if subs:
                out = "фильтр (подстроки): " + "; ".join(subs) + "\n" + out
        elif name in REG.actions:
            self.dirty = True   # действие плагина может менять состояние устройства
            rc, out = REG.actions[name].run(self, args)
        elif name == "look":
            q = str(args.get("question", "")).strip()
            allowed = self.looks
            hit = [x for x in allowed if x.strip().lower() == q.lower()] or \
                [x for x in allowed if q and (q.lower() in x.lower() or x.lower() in q.lower())]
            if not hit:
                why = f"разрешены только вопросы пункта: {allowed}" if allowed else "в пункте нет вопросов look"
                return self.step("look", {"question": q}, 2, f"look не выполнен: {why}")
            return self.look(hit[0])
        else:
            return None, f"неизвестный инструмент {name}"
        return self.step(name, args, rc, out)

    def look(self, q):
        rc, out = self.lib("screen.sh", f"look{self.ep}", "--shot")
        m = re.search(r"(/\S+\.png)", out)
        if not m:
            return self.step("look", {"question": q}, 1, "снимок не получен: " + out[-300:])
        shot = m.group(1)
        # детерминированные признаки того же момента для verify.py (модели не показываются): показ клавиатуры
        # по системе (mInputShown - запрос показа; у ADBKeyBoard окна нет, на снимке её не видно никогда) и
        # дерево UI рядом со снимком (история поиска и т.п.)
        # экран на время вопросов не меняется (агент ждёт), поэтому признаки снимаются параллельно с моделью-глазом:
        # дамп (2-6 с) и запрос клавиатуры уходят за ответ модели
        side = {}

        def evidence():
            try:
                side["imo"] = self.sh([str(EMU / "session.sh"), "run", "sh", "-c", '"$ADB" shell dumpsys input_method'], 30)[1]
                self.sh([str(EMU / "session.sh"), "run", "sh", "-c", f'ui.py dump --json > "{shot[:-4]}.ui.json"'], 60)
            except Exception as e:  # noqa: BLE001 - без признаков verify.py берёт ответ глаз, но молча терять их нельзя
                side["err"] = str(e)

        th = threading.Thread(target=evidence)
        th.start()
        img = img_b64(shot, 1280)
        answers, parts = [], []
        for eye in dict.fromkeys([self.a.eye, self.a.eye2]):
            t0 = time.time()
            try:
                ans = ask_vlm(eye, f"Смотри на скриншот экрана телефона. Вопрос: {q}\nОтветь одним словом: yes или no.",
                              img, timeout=180).lower()
                yn = "yes" if re.search(r"\byes\b|\bда\b", ans) else ("no" if re.search(r"\bno\b|\bнет\b", ans) else "?")
            except Exception as e:  # noqa: BLE001
                yn = "?"
                ans = f"ошибка модели: {e}"
            answers.append(yn)
            parts.append(f"{eye}={yn} {time.time() - t0:.1f} с")
        th.join()
        if "err" in side:
            print(f"ВНИМАНИЕ: признаки look (дамп, клавиатура) не сняты: {side['err']}")
        ime = re.search(r"mInputShown=(true|false)", side.get("imo", ""))
        # два глаза: ответ засчитывается, только если совпал
        final = answers[0] if len(set(answers)) == 1 else "?"
        return self.step("look", {"question": q}, 0 if final != "?" else 1,
                         f"{final} ({'; '.join(parts)}); снимок {shot}",
                         {"eyes": answers, "ime_shown": (ime.group(1) == "true") if ime else None})

    def item_prep(self, cmds):
        """«Подготовка пункта:» - ui-действия обвязки до модели. (ok, текст для модели, [шаги])."""
        lines, sids = [], []
        self.prep_failed = None
        for i, c in enumerate(cmds):
            prefix = tuple(cmds[:i + 1])
            if not c.startswith("ui "):
                self.dirty = True
                rc, out = self.lib("session.sh", "run", "prep.py", "--item", c, timeout=300)
                sid, _txt = self.step("prep", {"cmd": c, "by": "обвязка"}, rc, out)
                sids.append(sid)
                if rc != 0:
                    self.anomaly = self.anomaly or "prep FAIL: anomaly:" in out
                    self.prep_failed = prefix
                    return False, f"подготовка пункта: «{c}» не выполнено: {out[-200:]}", sids
                lines.append(f"[шаг {sid}] {c} - выполнено")
                continue
            if c.startswith(FILL_ADB):
                e = parse_input("Ввод: " + c[len(FILL_ADB):])
                if not e or e["operator"]:
                    self.prep_failed = prefix
                    return False, f"подготовка пункта: не разобрано «{c}»", sids
                sid, _txt = self.do_fill(e, "обвязка")
                sids.append(sid)
                if self.outs[sid][0] != 0:
                    self.prep_failed = prefix
                    return False, f"подготовка пункта: «{c}» не выполнено: {self.outs[sid][1][-200:]}", sids
                lines.append(f"[шаг {sid}] {c} - выполнено")
                continue
            m = PREP_RE.match(c)
            if not m:
                self.prep_failed = prefix
                return False, f"подготовка пункта: не разобрано «{c}»", sids
            act, arg, want = m.group(1), m.group(2).strip(), m.group(3)
            seen = []
            for _ in range(2):
                sid, _txt = self.call("ui", {"action": act, "arg": arg, "by": "обвязка"})
                sids.append(sid)
                seen += self.last_nav
                if self.outs[sid][0] == 0 and (not want or any(f": push {want} " in n for n in seen)):
                    break
                time.sleep(2)
            else:
                self.prep_failed = prefix
                return False, f"подготовка пункта: ui {act} «{arg}» - нет перехода push {want} (шаги {', '.join(sids)})", sids
            lines.append(f"[шаг {sid}] ui {act} «{arg}» - выполнено" + (f", открыт экран {want}" if want else ""))
        return True, "\n".join(lines), sids

    def restore(self, force=False):
        """Вернуть сеть, шрифт и состояние шагов адаптера. Без force - только если после прошлого возврата что-то менялось."""
        if not (self.dirty or force):
            return
        rc, out = self.lib("session.sh", "run", "prep.py", "--restore", timeout=90)
        if rc != 0:
            print(f"ВНИМАНИЕ: восстановление: {out[-300:]}")
        else:
            self.dirty = False

    def snapshot(self, name):
        """Снимок и дерево UI текущего экрана для verify.py; пути снимка в тексте шага."""
        # дамп и снимок - параллельно (один и тот же неподвижный экран); дамп пишется во временный файл, потому что
        # путь снимка известен только из вывода screen.sh
        tmp = self.out / f".{name}{self.ep}.ui.json"
        err = []

        def dump():
            try:
                self.sh([str(EMU / "session.sh"), "run", "sh", "-c", f'ui.py dump --json > "{tmp}"'], 60)
            except Exception as e:  # noqa: BLE001
                err.append(str(e))

        th = threading.Thread(target=dump)
        th.start()
        rc, out = self.lib("screen.sh", f"{name}{self.ep}", "--shot")
        th.join()
        if err:
            print(f"ВНИМАНИЕ: дерево UI снимка {name}{self.ep} не снято: {err[0]}")
        m = re.search(r"(/\S+\.png)", out)
        if m and tmp.is_file():
            shutil.move(str(tmp), m.group(1)[:-4] + ".ui.json")
        tmp.unlink(missing_ok=True)
        return rc if m else 1, out

    def final_state(self, clauses, log=False):
        """Состояние после вердикта модели - по нему сверяются условия экрана и лога. log - лог нужен и без условий
        (бюджеты request сверяются по нему)."""
        if verify.needs_screen(clauses):
            rc, out = self.snapshot("final")
            self.step("final", {"by": "обвязка"}, rc, out)
        if log or verify.needs_log(clauses):
            rc, out = self.lib("log.sh", "since", f"ep{self.ep}", "--all", "--full", "--max", "20000", timeout=90)
            path = self.out / "shots" / f"{self.ep}_final.log"
            path.parent.mkdir(exist_ok=True)
            path.write_text(out)
            # код log.sh since - от последнего grep, а не признак сбоя: лог получен, если есть шапка выборки
            got = 0 if out.startswith("с метки ") else 1
            self.step("final_log", {"by": "обвязка"}, got, out[:300], {"log": f"shots/{path.name}"})
        if verify.needs_bottom(clauses):
            before = None
            for _ in range(5):
                self.lib("session.sh", "run", "ui.py", "swipe", "up", timeout=60)
                time.sleep(1)
                _, now = self.lib("session.sh", "run", "ui.py", "dump", timeout=60)
                if now == before:
                    break
                before = now
            rc, out = self.snapshot("bottom")
            self.step("bottom", {"by": "обвязка"}, rc, out)

    def reset(self):
        """Перед эпизодом: приложение с нуля, на главной, метка лога."""
        self.restore()
        self.sh([str(EMU / "session.sh"), "run", "sh", "-c", f'"$ADB" shell am force-stop {config.load().package}'], 30)
        rc, out = self.lib("app.sh", "start", timeout=90)
        # после холодного старта дерево uiautomator пустое до минуты - модели его не отдаём
        t0 = time.time()
        while time.time() - t0 < 60:
            _, d = self.lib("session.sh", "run", "ui.py", "dump", timeout=60)
            if d.strip():
                break
        out += f"; дерево UI {'есть' if d.strip() else 'ПУСТО'} через {time.time() - t0:.0f} с"
        self.lib("log.sh", "mark", f"ep{self.ep}")
        # метка screen_state.sh одна на сессию: без неё первый screen эпизода показал бы события прошлого
        self.lib("log.sh", "mark", "screen")
        return self.step("reset", {}, rc, out)


def build_and_check(run, a):
    """Сборка (--build) или установка (--apk), затем сверка «Build commit:» в логе с хешем дерева приложения.
    Любой сбой - прогон не начинается (возврат текста причины)."""
    run.ep = "prep"
    apk = a.apk
    if a.build:
        rc, out = run.lib("app.sh", "build", *(["-t", a.target] if a.target else []), timeout=900)
        run.step("build", {}, rc, out)
        if rc != 0:
            return f"сборка не собралась: {out.splitlines()[-1] if out else rc}"
        m = re.search(r"^ok (\S+\.apk)", out, re.M)
        if not m:
            return f"сборка: не найден путь APK в выводе: {out[-300:]}"
        apk = m.group(1)
        run.setup.append(out.splitlines()[-1])
    if apk:
        rc, out = run.lib("app.sh", "install", apk, timeout=300)
        run.step("install", {"apk": apk}, rc, out)
        if rc != 0:
            return f"установка не удалась: {out[-300:]}"
        run.setup.append(out.splitlines()[-1])
    rc, tree = run.sh(config.load().tree_hash_cmd, 60)
    if rc != 0:
        return f"хеш дерева: {tree}"
    run.sh([str(EMU / "session.sh"), "run", "sh", "-c", f'"$ADB" shell am force-stop {config.load().package}'], 30)
    rc, out = run.lib("app.sh", "start", timeout=90)
    pid = re.search(r"pid=(\d+)", out)
    if rc != 0 or not pid:
        return f"приложение не запустилось: {out[-300:]}"
    got = None
    for _ in range(60):   # те же 30 с, но строка «Build commit:» ловится через <=0,5 с после появления, а не через 2
        _, log = run.lib("session.sh", "run", "sh", "-c", f'"$ADB" logcat -d -s flutter --pid={pid.group(1)}', timeout=30)
        m = re.search(config.load().build_hash_re, log)
        if m:
            got = m.group(1)
            break
        time.sleep(0.5)
    ok = got == tree.strip()
    line = f"Build commit в логе {got or 'не найден'}, дерево приложения {tree.strip()}: {'совпало' if ok else 'НЕ совпало'}"
    run.step("build_check", {}, 0 if ok else 1, line)
    run.setup.append(line)
    if not ok:
        return line + " - установленная сборка не из текущего дерева (пересобрать: --build)"
    run.dirty = True
    rc, out = run.lib("session.sh", "run", "prep.py", str(Path(a.task).resolve()), timeout=400)
    run.step("prep", {}, rc, out)
    run.setup.append((out.splitlines() or ["prep: пусто"])[-1])
    if rc != 0:
        return f"подготовка: {out[-400:]}"
    return None


def log_substrings(arg):
    """arg «log since» от модели - текст, не регулярка: подстроки строки лога через «, » (запятая без пробела
    остаётся в подстроке: ids=1,2). Префикс вывода (config.log_wrapper_re) и кавычки снимаем - в логе их нет."""
    out = []
    for p in re.split(r",\s+", (arg or "").strip()):
        wrap = config.load().log_wrapper_re
        p = (re.sub(wrap, "", p.strip()) if wrap else p.strip()).strip("«»\"' ")
        if p:
            out.append(p)
    return out


def ere_escape(s):
    """Буквальная подстрока для grep -E (log_slice.sh --grep)."""
    return re.sub(r"([\\.\[\](){}*+?|^$])", r"\\\1", s)


def tools_for(item):
    """Инструменты эпизода: у look вопрос - только из пункта; вопросов нет - look не даётся; fill - так же по записям «Ввод:»."""
    out = []
    for t in all_tools():
        if t["name"] == "fill":
            if not item.get("inputs"):
                continue
            t = json.loads(json.dumps(t))
            t["parameters"]["properties"]["entry"]["enum"] = [e["key"] for e in item["inputs"]]
        if t["name"] == "look":
            if not item["looks"]:
                continue
            t = json.loads(json.dumps(t))
            t["parameters"]["properties"]["question"]["enum"] = item["looks"]
        out.append(t)
    return out


def text_verdict(content):
    """Вердикт, написанный текстом вместо вызова (instruct так делает): «verdict: result pass, evidence [...], note "..."»
    или без слова result: «verdict blocked, evidence: [], note: "..."». Слово verdict - в начале строки: упоминание
    в середине фразы («иначе переходи к verdict blocked») вердиктом не считается."""
    m = TEXT_VERDICT_RE.search(content or "")
    if not m:
        return None
    ev = re.search(r"evidence\W*\[([^\]]*)\]", content)
    note = re.search(r"note\W*\"(.*)\"", content, re.S)
    return {"result": m.group(1).lower(), "evidence": re.findall(r"[\w.\-]+", ev.group(1)) if ev else [],
            "note": note.group(1) if note else content.strip()}


def chat(model, messages, timeout, tools, num_ctx=16384):
    body = {"model": model, "messages": messages, "tools": [{"type": "function", "function": t} for t in tools],
            "stream": False, "think": False, "options": {"temperature": 0.1, "num_ctx": num_ctx, "num_predict": NUM_PREDICT}}
    req = urllib.request.Request(OLLAMA_CHAT, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def episode(run, common, item, a, ep_id):
    run.ep, run.n = ep_id, 0
    run.looks = item["looks"]
    run.entries = {e["key"]: e for e in item.get("inputs", [])}
    run.operator_missed = False
    run.anomaly = False
    # бюджеты и каталог доказательств - в окружение шагов подготовки (prep.py читает их в prep.wait_until)
    run.env["TAPVERDICT_DIRECTIVES"] = json.dumps(item.get("directives") or {}, ensure_ascii=False)
    run.env["TAPVERDICT_EVIDENCE"] = str(run.evidence_dir)
    tools = tools_for(item)
    _, reset_out = run.reset()
    usage = {"prompt": 0, "out": 0, "turns": 0}
    state = f"Состояние после сброса:\n{reset_out}"
    prep_sids = []
    if item.get("prep"):
        ok, ptxt, prep_sids = run.item_prep(item["prep"])
        if not ok:
            return {"result": "не выполнено агентом", "evidence": [], "note": ptxt, "check": "обвязка",
                    **({"outcome": budget.ANOMALY} if run.anomaly else {})}, usage
        state += f"\n\nПодготовка пункта (сделала обвязка, повторять не нужно):\n{ptxt}"
    user = f"Общее:\n{common}\n\nПункт {item['id']}: {item['name']}\n{item['body']}\n\n{state}"
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    sids, retries = set(prep_sids), 0
    sigs, ncalls, empty = [], 0, 0
    seen = set()
    for turn in range(a.max_turns):
        if a.nudge_turn and turn + 1 == a.nudge_turn:
            msgs.append({"role": "user", "content": f"Идёт ход {a.nudge_turn} из {a.max_turns}. Данных достаточно - сейчас вызови verdict; "
                                                    "нет - сделай только то, чего не хватает, и вызови verdict."})
        try:
            r = chat(a.model, msgs, 600, tools, a.num_ctx)
        except Exception as e:  # noqa: BLE001
            return {"result": "blocked", "evidence": [], "note": f"ошибка модели: {e}", "check": "обвязка"}, usage
        usage["prompt"] = max(usage["prompt"], r.get("prompt_eval_count", 0))
        usage["out"] += r.get("eval_count", 0)
        usage["turns"] = turn + 1
        msg = r.get("message", {})
        calls = msg.get("tool_calls") or []
        msgs.append({"role": "assistant", "content": msg.get("content", ""), **({"tool_calls": calls} if calls else {})})
        tv = None if calls else text_verdict(msg.get("content"))
        if not calls:
            run.step("text", {}, 0, msg.get("content", "") or "(пусто)",
                     {"eval": r.get("eval_count", 0), "sec": round(r.get("total_duration", 0) / 1e9, 1),
                      **({"verdict_text": True} if tv else {})})
        if tv:
            calls = [{"function": {"name": "verdict", "arguments": tv}}]
        if not calls:
            empty = empty + 1 if not (msg.get("content") or "").strip() else 0
            if empty >= MAX_EMPTY:
                return {"result": "blocked", "evidence": [], "check": "обвязка",
                        "note": f"{MAX_EMPTY} пустых ответа модели подряд"}, usage
            msgs.append({"role": "user", "content": "Продолжай инструментами; закончи пункт вызовом verdict."})
            continue
        empty = 0
        if len(calls) > MAX_CALLS_PER_TURN:
            msgs.append({"role": "user", "content": f"За ход выполняются первые {MAX_CALLS_PER_TURN} вызова, остальные отброшены: смотри результат, потом решай."})
        for tc in calls[:MAX_CALLS_PER_TURN]:
            fn = tc.get("function", {})
            name, args = fn.get("name"), fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if name == "verdict":
                raw = args.get("evidence") or []
                ev = [str(e).replace("шаг", "").strip() for e in (raw if isinstance(raw, list) else [raw])]
                bad = [e for e in ev if e not in sids]
                if (bad or not ev) and retries == 0:
                    retries += 1
                    msgs.append({"role": "tool", "content": f"evidence должно ссылаться на номера шагов этого пункта: {sorted(sids)}; неверные: {bad or 'пусто'}. Вызови verdict снова."})
                    continue
                args["evidence"] = ev
                args["check"] = "ok" if ev and not bad else f"без доказательств ({bad or 'пусто'})"
                weak = [e for e in ev if e in run.outs and (run.outs[e][0] != 0 or any(w in run.outs[e][1] for w in (*WEAK, *REG.weak_marks)))]
                if weak and args["check"] == "ok":
                    args["check"] = f"сомнительно: шаги {', '.join(weak)} без исхода или со сбоем инструмента"
                acted = [n for n in sigs if n.startswith(("ui", "fill", *(k for k, v in REG.actions.items() if v.acts)))]
                if args.get("result") in ("pass", "fail") and not acted and args["check"] == "ok":
                    args["check"] = "сомнительно: вердикт без единого действия на экране в пункте"
                return args, usage
            sig = name + json.dumps(args, sort_keys=True, ensure_ascii=False)
            sigs.append(sig)
            ncalls += 1
            if ncalls > MAX_CALLS:
                return {"result": "blocked", "evidence": [], "note": f"больше {MAX_CALLS} вызовов без verdict", "check": "обвязка"}, usage
            if sigs[-3:] == [sig] * 3:
                msgs.append({"role": "tool", "content": "Третий одинаковый вызов подряд не выполнен: результат не изменится. Сделай другое действие или verdict."})
                continue
            if a.no_repeat and name not in ("screen", "look", "ui", "fill"):
                if sig in seen:
                    msgs.append({"role": "tool", "content": "Этот вызов с теми же аргументами уже был, не выполнен. Смотри прежний результат; сделай другое действие или verdict."})
                    continue
                if name in REG.actions and REG.actions[name].acts:
                    seen.clear()    # после действия прежние чтения лога могут дать новое
                seen.add(sig)
            elif a.no_repeat and name in ("ui", "fill"):
                seen.clear()
            sid, text = run.call(name, args)
            if sid:
                sids.add(sid)
            msgs.append({"role": "tool", "content": text})
            if run.operator_missed:   # оператор не ответил: пункт без значения не проверить, повторы только мешают
                return {"result": "не выполнено агентом", "evidence": [], "check": "обвязка", "no_retry": True,
                        "note": text[-200:]}, usage
    return {"result": "blocked", "evidence": [], "note": f"лимит {a.max_turns} ходов без verdict", "check": "обвязка"}, usage


def report(out, title, a, rows, steps_file):
    steps = {}
    if steps_file.exists():
        for line in steps_file.read_text().splitlines():
            s = json.loads(line)
            steps[s["step"]] = s
    eyes = "` и `".join(dict.fromkeys([a.eye, a.eye2]))
    L = [f"# Отчёт агента: {title}", "",
         f"Модель-агент `{a.model}`, глаза look `{eyes}`, {time.strftime('%d.%m.%Y %H:%M')}. Вердикты - модели; "
         "доказательства - механический журнал шагов (steps.jsonl), не пересказ модели.", "",
         "| Пункт | Вердикт | Проверка ссылок | Ходов | Сек | Заметка агента |", "|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r.get('ep', r['id'])} {r['name']} | {r['result']} | {r.get('check', '-')} | {r.get('turns', '-')} | {r.get('sec', '-')} | {r.get('note', '').replace('|', '/')} |")
    if getattr(a, "setup", None):
        L += ["", "## Сборка и подготовка", ""] + [f"- {x}" for x in a.setup]
    videos = [f"- {r['ep']}: [{v}]({v})" for r in rows if "ep" in r for v in video.files(out, r["ep"])]
    if videos:
        L += ["", "## Видео", ""] + videos
    L += ["", "## Доказательства", ""]
    for r in rows:
        for e in r.get("evidence", []):
            s = steps.get(e)
            if s:
                first = s["out"].strip().splitlines()[:3]
                L.append(f"- {r['id']} / шаг {e} `{s['tool']} {json.dumps(s['args'], ensure_ascii=False)}`: {' / '.join(first)[:300]}")
    (out / "report.md").write_text("\n".join(L) + "\n")


IME_ASK = '"$ADB" shell settings get secure default_input_method'


def preflight(run, items, operator):
    """Пункты с вводом, которые нельзя начать: [(пункт, причина)]. Строка «Ввод:» не разобрана; оператор нужен, а флага
    --operator нет; «клавиши» с не-ASCII; не-ASCII значение при невыбранной ADBKeyBoard (один запрос к устройству и только
    если нужен). Такой пункт получает результат без эпизодов и повторов: эпизод с холодным стартом ради заведомого отказа - потеря."""
    why, wide = {}, {}
    for it in items:
        if it["skip"] is not None:
            continue
        ents = it.get("inputs", []) + it.get("prep_inputs", [])
        r = []
        if it.get("input_errors"):
            r.append("не разобрана строка ввода: " + "; ".join(it["input_errors"]))
        if it.get("directive_errors"):
            r.append("директивы задания: " + "; ".join(it["directive_errors"]))
        if not operator and any(e["operator"] for e in ents):
            r.append("нужен оператор для передачи значения: запустите с --operator")
        bad = [e["value"] for e in ents if e["mode"] == "keys" and e["value"] and not e["value"].isascii()]
        if bad:
            r.append(f"способ «клавиши» вводит только ASCII: {bad}")
        w = [e["value"] for e in ents if e["value"] and not e["value"].isascii() and e["mode"] != "keys"]
        if w:
            wide[it["id"]] = w
        if r:
            why[it["id"]] = r
    if wide:
        _, ime = run.sh([str(EMU / "session.sh"), "run", "sh", "-c", IME_ASK], 30)
        if "adbkeyboard" not in ime.lower():
            for iid, w in wide.items():
                why.setdefault(iid, []).append(
                    f"значение {w} не ASCII, а клавиатура ADBKeyBoard не выбрана на устройстве (сейчас: {ime.strip() or '?'}); "
                    "ime set com.android.adbkeyboard/.AdbIME")
    return [(it, "; ".join(why[it["id"]])) for it in items if it["id"] in why]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    plugins.load()
    cfg = config.load()
    ap.add_argument("--model", default=cfg.model)
    ap.add_argument("--eye")
    ap.add_argument("--eye2", default=cfg.eye2, help="второй глаз для look (ответ - при совпадении)")
    ap.add_argument("--retries", type=int, default=2, help="повторов нерешённого пункта")
    ap.add_argument("--items")
    ap.add_argument("--apk")
    ap.add_argument("--build", action="store_true", help="сборка и установка из текущего дерева приложения")
    ap.add_argument("--target", help="точка входа сборки для --build (путь от каталога приложения)")
    ap.add_argument("--max-turns", type=int, default=14)
    ap.add_argument("--num-ctx", type=int, default=16384, help="контекст модели-агента")
    ap.add_argument("--nudge-turn",type=int, default=0, help="на этом ходу напомнить про verdict (0 - нет)")
    ap.add_argument("--no-repeat", action="store_true", help="не выполнять повторный вызов с теми же аргументами (кроме screen, look, ui)")
    ap.add_argument("--repeat", type=int, default=0, help="замер: каждый пункт ровно N раз вместо повторов до решения")
    ap.add_argument("--operator", action="store_true", help="разрешить пунктам запрашивать значение у оператора (строки «Ввод: от оператора …»)")
    ap.add_argument("--operator-timeout", type=int, default=300, help="сколько секунд ждать ответ оператора")
    ap.add_argument("--no-audit", action="store_true", help="не запускать audit.py в конце")
    ap.add_argument("--video", action="store_true", help="писать видео каждого эпизода в runs/<время>/video/")
    ap.add_argument("--keep-session", action="store_true", help="не делать emu_session down в конце")
    ap.add_argument("--owner", default=f"{uuid.uuid4().hex[:8]}-emu-agent")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    a.eye = a.eye or a.model
    a.task = str(Path(a.task).resolve())
    title, common, items = parse_task(a.task)
    if a.items:
        want = set(a.items.split(","))
        items = [i for i in items if i["id"] in want]
    if a.dry:
        print(f"{title}: {len(items)} пунктов; Общее {len(common)} симв.")
        for i in items:
            state = f"пропуск: {i['skip']}" if i["skip"] is not None else f"{len(i['body'])} симв., look: {i['looks']}, подготовка: {i['prep']}, ввод: {[e['key'] for e in i['inputs']]}" + (f", ОШИБКИ ввода: {i['input_errors']}" if i["input_errors"] else "") + (f", бюджеты: {sorted(i['directives']['budgets'])}" if i["directives"]["budgets"] else "") + (f", ОШИБКИ директив: {i['directive_errors']}" if i["directive_errors"] else "")
            print(f"  {i['id']} {i['name']} - {state}")
        return
    out = Path(cfg.runs_dir) / time.strftime("%Y-%m-%d_%H%M%S")
    out.mkdir(parents=True)
    run = Runner(a, out)
    rc, up = run.lib("session.sh", "up", "--agent", a.model, "--goal", title, timeout=300)
    print(up)
    if rc != 0:
        sys.exit(f"emu_session up: rc={rc}")
    rows = []
    broken = {}  # начало подготовки -> сбоев подряд
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("прогон остановлен (SIGTERM)"))
    clauses = {k: v["clauses"] for k, v in verify.parse_task(a.task).items()}
    try:
        a.setup = run.setup
        for it, note in preflight(run, items, a.operator):
            row = {"id": it["id"], "ep": it["id"], "name": it["name"], "result": "не выполнено агентом",
                   "note": "заблокировано обвязкой: " + note, "check": "обвязка", "evidence": []}
            rows.append(row)
            with (out / "verdicts.jsonl").open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"{row['id']}: {row['result']} ({row['note'][:200]})")
        done = {r["id"] for r in rows}
        items = [i for i in items if i["id"] not in done]
        why = build_and_check(run, a)
        for x in run.setup:
            print(x)
        if why:
            sys.exit(f"прогон не начат: {why}")
        for it in items:
            if it["skip"] is not None:
                row = {"id": it["id"], "ep": it["id"], "name": it["name"], "result": "не выполнено агентом", "note": it["skip"], "evidence": []}
                rows.append(row)
                with (out / "verdicts.jsonl").open("a") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(f"{row['id']}: {row['result']} ({row['note'][:150]})")
                continue
            dirs = it.get("directives") or {}
            retries = dirs.get("retries", a.retries)     # «Retries: N» в задании заменяет --retries
            # лог эпизода нужен и без условий «Сверки»: по нему сверяются бюджеты request; экран и лог ветвей Flow - на случай, что ветвь сработает
            need_log = any(b["metric"] == "request" for b in dirs.get("budgets", {}).values())
            state_clauses = clauses.get(it["id"], []) + [c for f in it.get("flows", {}).values() for c in f["expect"]]
            for attempt in range(1, (a.repeat or retries + 1) + 1):
                ep_id = it["id"] if attempt == 1 else f"{it['id']}-{attempt}"
                dead = None if a.repeat else broken_prep(broken, it["prep"])
                if dead:
                    note = f"не запускался: подготовка «{'; '.join(dead)}» не выполнилась {BROKEN_AFTER} раза подряд"
                    if attempt == 1:
                        row = {"id": it["id"], "ep": it["id"], "name": it["name"], "result": "не выполнено агентом",
                               "note": note, "evidence": []}
                        rows.append(row)
                        with (out / "verdicts.jsonl").open("a") as f:
                            f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    print(f"{ep_id}: {note}")
                    break
                run.prep_failed = None
                t0 = time.time()
                record = a.video or dirs.get("measure") == "video"
                rec = video.Recorder(run.sh, EMU / "session.sh", out, ep_id) if record else contextlib.nullcontext()
                with rec:
                    v, usage = episode(run, common, it, a, ep_id)
                    note_prep(broken, it["prep"], run.prep_failed)
                    if v["result"] != "не выполнено агентом":
                        run.final_state(state_clauses, log=need_log)
                row = {"id": it["id"], "ep": ep_id, "attempt": attempt, "name": it["name"], **v, **usage,
                       "sec": round(time.time() - t0)}
                rows.append(row)
                with (out / "verdicts.jsonl").open("a") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                res = verify.verify_run(out, a.task, write=False)[it["id"]]
                print(f"{ep_id}: агент {row['result']} ({row.get('check', '-')}, {row.get('sec', 0)} с); "
                      f"правила {res['attempts'][-1][2]}; итог {res['final']}. {row.get('note', '')[:120]}")
                if v.get("no_retry"):
                    break
                # аномалия среды повторяется только по явной директиве «Retries:» пункта (или «## Общее»); --retries её не повторяет
                if v.get("outcome") == budget.ANOMALY and "retries" not in dirs:
                    break
                fin = res["final"]
                # повтор: пункт не решён и ещё может решиться (после «fail» - воспроизвести, конфликт - стоп)
                results = [x[2] for x in res["attempts"]]
                if not a.repeat and (fin in ("принято", "дефект", "поведение не из задания") or ("подтверждено" in results and "fail по правилам" in results)):
                    break
    finally:
        run.restore(force=True)
        report(out, title, a, rows, run.steps)
        if rows:
            res = verify.verify_run(out, a.task)
            print(f"итог: {verify.summary_line(res)}\nсверка: {out / 'verify.md'}")
            print(f"отметки run_stats: {verify.mark_run(out, a.task)}")
            if not a.no_audit:
                rc, txt = run.sh([sys.executable, str(HERE / "audit.py"), str(out), "--task", str(a.task)], 1800)
                print(txt.splitlines()[-1] if txt else f"audit.py rc={rc}")
        if not a.keep_session:
            print(run.lib("session.sh", "down", timeout=120)[1])
        print(f"отчёт: {out / 'report.md'}")


if __name__ == "__main__":
    main()
