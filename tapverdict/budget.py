"""Бюджеты ожиданий, доказательства при превышении и директивы файла задания. Без устройства и без зависимости от приложения.

Директивы (строки `Ключ: значение` в «## Общее» и в пункте; пункт заменяет одноимённую директиву из «## Общее»):
  Budget: <метрика> <= <время> [on exceed: <действие>, …]
      метрика: feedback | settle | request <METHOD|*> <путь>      время: 1s, 500ms, 2.5s
      действие: capture | warn | fail | flow <имя>               без on exceed - «fail, capture»
  Abort: <время>           предел ожидания обвязки: не норма, а отказ (исход anomaly)
  Retries: <N>             повторов пункта (явное число; без директивы - параметр --retries прогона)
  Measure: default|video   чем измерять; video - запись экрана на время пункта
  Capture: shot, dump, log   что снимать при превышении (по умолчанию все три)
Раздел «## Flow <имя>» - ветвь, на которую ссылается `on exceed: flow <имя>`: `Capture:` и `Expect: <условие>; …`
(условия как в «Сверка:»; проверяются, только если ветвь сработала).
Синонимы прежних ключей: Setup: = «Подготовка пункта:», Check: = «Сверка:», Input: = «Ввод:».

Исходы: pass, fail (норма приложения нарушена), anomaly (среда или обвязка), flaky (прошёл с повтора), not measured.
"""
import fnmatch
import json
import re
import threading
import time
from pathlib import Path

PASS, FAIL, ANOMALY, FLAKY, NOT_MEASURED = "pass", "fail", "anomaly", "flaky", "not measured"

ALIASES = {"Setup": "Подготовка пункта", "Check": "Сверка", "Input": "Ввод"}
ALIAS_RE = re.compile(r"^(" + "|".join(ALIASES) + r"):", re.M)
DIRECTIVE_RE = re.compile(r"^(Budget|Abort|Retries|Measure|Capture|Expect):[ \t]*(.*)$", re.M)
DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|s)$")
BUDGET_RE = re.compile(r"(feedback|settle|request\s+(GET|PUT|POST|PATCH|DELETE|\*)\s+(\S+))\s*<=\s*(\S+?)"
                       r"(?:\s+on exceed:\s*(.+))?$")
ACTIONS = ("capture", "warn", "fail")
PARTS = ("shot", "dump", "log")
DEFAULT_ACTIONS = ["fail", "capture"]
MEASURES = ("default", "video")
FLOW_HEAD_RE = re.compile(r"Flow (\S+)\s*$")


def parse_duration(text):
    """Секунды по «1s», «500ms», «2.5s»; ValueError - не разобрано."""
    m = DURATION_RE.fullmatch(text.strip())
    if not m:
        raise ValueError(f"время {text!r}: ожидается число с ms или s, например 1s или 500ms")
    return float(m.group(1)) / (1000 if m.group(2) == "ms" else 1)


def canonical(text):
    """Текст задания с английскими синонимами прежних ключей, приведёнными к русским (читают оба разборщика)."""
    return ALIAS_RE.sub(lambda m: ALIASES[m.group(1)] + ":", text)


def split_directives(text):
    """(текст без строк директив, [(ключ, значение)]). Строки Expect: не снимаются вне раздела Flow (там их разбирает parse_flows)."""
    found, keep = [], []
    for line in text.splitlines():
        m = DIRECTIVE_RE.match(line)
        if m and m.group(1) != "Expect":
            found.append((m.group(1), m.group(2).strip()))
        else:
            keep.append(line)
    return "\n".join(keep), found


def parse_budget(value):
    """Бюджет из значения директивы Budget: {"key", "metric", "method", "path", "limit", "actions", "flow"}; ValueError."""
    m = BUDGET_RE.fullmatch(value.strip())
    if not m:
        raise ValueError(f"Budget: не разобрано {value!r} (формат: feedback|settle|request <METHOD> <путь> <= 1s [on exceed: capture, fail])")
    spec, method, path, limit, acts = m.groups()
    metric = "request" if spec.startswith("request") else spec
    actions, flow = [], None
    for a in [x.strip() for x in (acts or "").split(",") if x.strip()] or DEFAULT_ACTIONS:
        if a.startswith("flow "):
            flow = a[5:].strip()
            if not flow:
                raise ValueError("Budget: flow без имени")
        elif a in ACTIONS:
            actions.append(a)
        else:
            raise ValueError(f"Budget: неизвестное действие {a!r} (capture, warn, fail, flow <имя>)")
    return {"key": f"request {method} {path}" if metric == "request" else metric, "metric": metric,
            "method": method, "path": path, "limit": parse_duration(limit), "actions": actions, "flow": flow}


def parse_directives(found):
    """Словарь директив по [(ключ, значение)]: {"budgets": {ключ: бюджет}, "abort", "retries", "measure", "capture"} + "errors"."""
    d = {"budgets": {}, "errors": []}
    errors = d["errors"]
    for key, val in found:
        try:
            if key == "Budget":
                b = parse_budget(val)
                d["budgets"][b["key"]] = b
            elif key == "Abort":
                d["abort"] = parse_duration(val)
            elif key == "Retries":
                if not val.isdigit():
                    raise ValueError(f"Retries: ожидается целое число, а не {val!r}")
                d["retries"] = int(val)
            elif key == "Measure":
                if val not in MEASURES:
                    raise ValueError(f"Measure: {val!r} - допустимо {', '.join(MEASURES)}")
                d["measure"] = val
            elif key == "Capture":
                parts = [p.strip() for p in val.split(",") if p.strip()]
                bad = [p for p in parts if p not in PARTS]
                if bad or not parts:
                    raise ValueError(f"Capture: {bad or val!r} - допустимо {', '.join(PARTS)}")
                d["capture"] = parts
        except ValueError as e:
            errors.append(str(e))
    return d


def find_budget(budgets, key):
    """Бюджет по ключу; для «request <METHOD> <путь>» - и по шаблону: бюджет `request * /api/*/cart` подходит к запросу
    `request PUT /api/v2/cart`. None - бюджета нет."""
    if key in budgets:
        return budgets[key]
    if key.startswith("request "):
        parts = key.split(" ", 2)
        if len(parts) == 3:
            for b in budgets.values():
                if b["metric"] == "request" and b["method"] in ("*", parts[1]) and fnmatch.fnmatchcase(parts[2], b["path"]):
                    return b
    return None


def merge(common, item):
    """Директивы пункта поверх «## Общее»: одноимённая директива пункта заменяет общую целиком, бюджеты - по ключу метрики."""
    out = {k: v for k, v in common.items() if k not in ("budgets", "errors")}
    out.update({k: v for k, v in item.items() if k not in ("budgets", "errors")})
    out["budgets"] = {**common.get("budgets", {}), **item.get("budgets", {})}
    out["errors"] = [*common.get("errors", []), *item.get("errors", [])]
    return out


def parse_flows(text):
    """{имя: {"capture": [...], "expect": [условие, …], "errors": [...]}} по разделам «## Flow <имя>»."""
    flows = {}
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        head, _, body = block.partition("\n")
        m = FLOW_HEAD_RE.fullmatch(head.strip())
        if not m:
            continue
        _, found = split_directives(body)
        d = parse_directives([f for f in found if f[0] == "Capture"])
        expect = [c.strip() for x in DIRECTIVE_RE.finditer(body) if x.group(1) == "Expect"
                  for c in x.group(2).split(";") if c.strip()]
        flows[m.group(1)] = {"capture": d.get("capture", list(PARTS)), "expect": expect, "errors": d["errors"]}
    return flows


def validate(directives, flows):
    """Ошибки директив пункта: разбор, ссылки на ветви, предел короче нормы."""
    errors = list(directives.get("errors", []))
    abort = directives.get("abort")
    for b in directives.get("budgets", {}).values():
        if b["flow"] and b["flow"] not in flows:
            errors.append(f"Budget {b['key']}: нет раздела «## Flow {b['flow']}»")
        if abort is not None and b["metric"] in ("request", "settle") and abort < b["limit"]:
            errors.append(f"Abort {abort:g}s короче нормы {b['key']} ({b['limit']:g}s)")
    for name, f in flows.items():
        errors += [f"Flow {name}: {e}" for e in f["errors"]]
    return errors


def split_text(text):
    """(текст без директив, директивы) по куску задания («## Общее» или тело пункта)."""
    rest, found = split_directives(text)
    return rest, parse_directives(found)


# --- ожидание ---------------------------------------------------------------------------------------------------

class Wait:
    """Итог ожидания: ok - состояние наступило; elapsed - секунд; value - то, что вернуло условие; exceeded - бюджет превышен
    (сработало, даже если состояние затем наступило); outcome - pass | anomaly (предел вышел без состояния)."""

    def __init__(self, ok, elapsed, value=None, exceeded=False, what=""):
        self.ok, self.elapsed, self.value, self.exceeded, self.what = ok, elapsed, value, exceeded, what
        self.outcome = PASS if ok else ANOMALY

    def record(self, **extra):
        return {"what": self.what, "ok": self.ok, "outcome": self.outcome, "elapsed": round(self.elapsed, 3),
                "exceeded": self.exceeded, **extra}


def wait_until(cond, what, abort, budget=None, on_exceed=None, poll=0.3, clock=time.monotonic, sleep=time.sleep):
    """Ждать, пока cond() вернёт истинное. budget - норма (секунд): при превышении один раз вызывается on_exceed(elapsed), ожидание
    продолжается; abort - предел (секунд): без состояния до него - отказ (Wait.ok == False, outcome anomaly). poll - частота опроса,
    не задержка эффекта: между опросами проходит и время самого cond (дамп, лог). Предел обязателен: ожидание без отказа не бывает."""
    if abort is None or abort <= 0:
        raise ValueError("wait_until: нужен предел abort > 0")
    t0, fired = clock(), False
    while True:
        value = cond()
        now = clock() - t0
        if value:
            return Wait(True, now, value, fired, what)
        if budget is not None and not fired and now > budget:
            fired = True
            if on_exceed:
                on_exceed(now)
        if now >= abort:
            return Wait(False, now, value, fired, what)
        sleep(poll)


# --- запросы по логу ----------------------------------------------------------------------------------------------

REQ_RE = re.compile(r"(\d\d:\d\d:\d\d\.\d{3})\s.*?\[http-(request|response|error)\]\s*\|[^|]*\|\s*(\w+)\s+(\S+)(.*)")


def url_path(url):
    return re.sub(r"\?.*$", "", re.sub(r"^https?://[^/]+", "", url))


def _sec(hms):
    h, m, s = hms.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def parse_requests(log):
    """[{"method", "path", "t", "dur", "kind", "status"}] по строкам logcat приложения. Запрос и ответ связываются по методу и пути в порядке
    появления (RequestId у запроса null). kind - response | error | None (ответа в срезе нет)."""
    out, pending = [], {}
    for line in log.splitlines():
        m = REQ_RE.search(line)
        if not m:
            continue
        t, phase, method, url, rest = m.groups()
        key = (method, url_path(url))
        if phase == "request":
            rec = {"method": method, "path": key[1], "t": t, "dur": None, "kind": None, "status": None}
            pending.setdefault(key, []).append(rec)
            out.append(rec)
        elif pending.get(key):
            rec = pending[key].pop(0)
            dur = _sec(t) - _sec(rec["t"])
            rec["dur"] = round(dur + 86400 if dur < 0 else dur, 3)
            rec["kind"] = phase
            st = re.search(r"Status:\s*(\S+)", rest)
            rec["status"] = st.group(1) if st else None
    return out


def evaluate_requests(log, budgets):
    """Запросы, превысившие бюджеты request: [{"budget", "limit", "method", "path", "t", "dur", "kind", "status"}] и число проверенных.
    Запрос без ответа в срезе в превышения не входит (конец среза неотличим от зависания) - в open."""
    reqs = parse_requests(log)
    exceeded, checked, open_, longest = [], 0, [], 0.0
    for b in (x for x in budgets.values() if x["metric"] == "request"):
        for r in reqs:
            if (b["method"] not in ("*", r["method"])) or not fnmatch.fnmatchcase(r["path"], b["path"]):
                continue
            if r["dur"] is None:
                open_.append({"budget": b["key"], **r})
                continue
            checked += 1
            longest = max(longest, r["dur"])
            if r["dur"] > b["limit"]:
                exceeded.append({"budget": b["key"], "limit": b["limit"], **r})
    return {"exceeded": exceeded, "checked": checked, "open": open_, "max": longest}


# --- доказательства -----------------------------------------------------------------------------------------------

FILES = {"shot": "shot.png", "dump": "dump.json", "log": "log.txt"}


class Evidence:
    """Набор доказательств в каталоге прогона: <dir>/<имя>/{shot.png, dump.json, log.txt, meta.json}. Не больше limit наборов на прогон
    (зависания не должны забить диск). Части снимаются по порядку (shot первым: экран меняется быстрее, чем снимается дамп);
    в meta.json - момент каждой части и сбой, если был."""

    def __init__(self, directory, limit=5, clock=time.time):
        self.dir, self.limit, self.clock = Path(directory), limit, clock
        self.lock = threading.Lock()

    def count(self):
        return sum(1 for p in self.dir.iterdir() if p.is_dir()) if self.dir.is_dir() else 0

    def capture(self, name, parts, wanted=PARTS, meta=None):
        """parts - {имя: функция() -> bytes|str}; снимаются wanted в порядке PARTS. Возвращает путь набора или None (лимит исчерпан)."""
        with self.lock:
            if self.count() >= self.limit:
                return None
            d = self.dir / re.sub(r"[^\w.-]+", "_", name)
            d.mkdir(parents=True, exist_ok=True)
        info = {**(meta or {}), "name": name, "parts": {}}
        for p in PARTS:
            if p not in wanted or p not in parts:
                continue
            t = self.clock()
            try:
                data = parts[p]()
                (d / FILES[p]).write_bytes(data if isinstance(data, bytes) else str(data).encode())
                info["parts"][p] = {"t": round(t, 3), "took": round(self.clock() - t, 3), "bytes": (d / FILES[p]).stat().st_size}
            except Exception as e:  # noqa: BLE001 - набор доказательств не должен ронять ожидание
                info["parts"][p] = {"t": round(t, 3), "error": str(e)[:200]}
        (d / "meta.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
        return d
