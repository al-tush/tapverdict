#!/usr/bin/env python3
"""Сверщик прогона агента на правилах, без модели.

  verify.py <каталог прогона> [--task <задание.md>] [--mark]   (--mark - отметки действий в базе успешности)

Берёт steps.jsonl и verdicts.jsonl прогона. По каждому пункту:
- шаги действий плагинов сверяет сверка этого действия; чего по пункту не сделано - проверки required;
- строка пункта «Сверка: <условие>; <условие>; …» (модель её не видит) - условия:
    возврат BACK|Назад → <экран>   по порядку: N-й возврат (ui key BACK / ui tap «Назад», после
                                   которого в журнале шага есть pop) - pop с prev: <экран>
                                   (корень - «/»); число возвратов = числу условий
    look «<часть вопроса>» = yes|no  все шаги look с таким вопросом (без учёта регистра) дали этот
                                   ответ, и такой шаг есть (ответ не yes/no - «сомнительно»); при условиях возврата - только look после
                                   первого возврата на последний экран из них
    pop корневого маршрута («pop /») возвратом не считается - «частично»
    одно нажатие возврата закрыло больше одного маршрута (экран или шторку сверх нужного) - «частично»
    возврат на экран T (не «/»): T должен открываться в эпизоде (push T) до возврата, иначе «частично»;
    pop самого T - не возврат на него, «частично»
    человек: <что проверить>       правилами не проверяется - пункт не выше «частично»
    введено «<значение>» в «<поле>»  шаг fill с таким значением в такое поле (подстрока имени, без учёта регистра) и фактическое
    введено в «<поле>»             значение поля совпало: расхождение при заданном «ожидается» - fail по правилам, без заданного
                                   (маска, обрезка не объявлены) или поле пустое / не найдено - «сомнительно»; шага нет - «частично»;
                                   вторая форма - для значения от оператора (какое именно, правила не знают)
    экран и лог после вердикта модели (снимает обвязка, шаги final, bottom, final_log):
    якорь «T»                      экран тот, что нужен; нет T - остальные условия экрана не выше «частично»
    на экране «T» / внизу «T»      T есть в дереве UI или OCR снимка (внизу - после прокрутки до конца)
    нет на экране «T»              T нет ни на одном из этих снимков
    порядок «A» → «B» → …          сверху вниз по дереву UI
    в логе «S» / нет в логе «S»    подстрока в логе эпизода; «… после «M»» - только после первой строки с M
    (при несовпавшем якоре условия лога тоже не выше «частично»)
    остальные условия - из плагинов
  Переходы после ui key/tap пишет в шаг обвязка (поле nav), не модель.
Итог попытки (эпизода): подтверждено (все правила ok, агент pass), fail по правилам (wrong), иное поведение
(other), сомнительно (weak), частично (partial), расхождение (правила ok, агент не pass), не выполнено.
Старшинство: fail > иное > сомнительно > частично.
Итог пункта по попыткам (эпизоды «5», «5-2», «5-3»): принято - есть «подтверждено» и нет «fail по правилам»;
дефект - «fail по правилам» не меньше двух раз и нет «подтверждено»; поведение не из задания - «иное поведение»
не меньше двух раз, нет «подтверждено» и «fail»; иначе не решено.
Вердикт агента - только одно из данных. Вывод: verify.md в каталоге прогона и сводка в stdout.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tapverdict import budget, config, plugins  # noqa: E402
from tapverdict.plugins import REG  # noqa: E402

CORE = Path(__file__).resolve().parents[1]
STATS = Path(__file__).resolve().parent / "stats.py"
OCR_BIN = CORE / "emu" / "vision_ocr"


def load_jsonl(p):
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []


def parse_task(path):
    text = budget.canonical(Path(path).read_text())
    flows, items, common = budget.parse_flows(text), {}, {"budgets": {}, "errors": []}
    blocks = [b.partition("\n") for b in re.split(r"^## ", text, flags=re.M)[1:]]
    for head, _, body in blocks:
        if head.startswith("Общее"):
            common = budget.split_text(body)[1]
    for head, _, body in blocks:
        m = re.match(r"Пункт (\w+):\s*(.+)", head)
        if m:
            body, own = budget.split_text(body)
            sv = re.search(r"^Сверка:\s*(.+)$", body, re.M)
            clauses = [c.strip() for c in sv.group(1).split(";") if c.strip()] if sv else []
            items[m.group(1)] = {"name": m.group(2).strip(), "body": body, "clauses": clauses,
                                 "directives": budget.merge(common, own), "flows": flows}
    return items


def episode_log(ep, run):
    """Текст лога эпизода (его снимает обвязка шагом final_log) или None."""
    for s in ep:
        if s["tool"] == "final_log" and s.get("log") and run is not None and (Path(run) / s["log"]).is_file():
            return (Path(run) / s["log"]).read_text(errors="replace")
    return None


def budget_events(ep):
    """События ожиданий, которые печатает prep.py строкой «BUDGET {json}» (бюджет превышен или предел вышел)."""
    out = []
    for s in ep:
        for ln in (s.get("out") or "").splitlines() if s["tool"] == "prep" else []:
            if ln.startswith("BUDGET "):
                try:
                    out.append(json.loads(ln[7:]))
                except ValueError:
                    pass
    return out


def budget_checks(ep, it, run):
    """([(статус или None, заметка)], {сработавшие ветви Flow}) по бюджетам пункта.
    Превышение с действием fail - wrong (fail по правилам); бюджет с fail, который нечем измерить, - partial (не pass); остальное -
    заметка без статуса: соблюдённый бюджет пункт не подтверждает, он только может его завалить."""
    budgets = (it.get("directives") or {}).get("budgets") or {}
    out, taken = [], set()
    log = episode_log(ep, run) if budgets else None
    events = budget_events(ep) if budgets else []
    for key, b in budgets.items():
        fail, label = "fail" in b["actions"], f"бюджет {key} <= {b['limit']:g} с"
        over, seen = [], False
        if b["metric"] == "request" and log is not None:
            r = budget.evaluate_requests(log, {key: b})
            seen = True          # лог просмотрен: запросов может и не быть - это не «нечем измерить»
            over = [f"{e['method']} {e['path']} {e['dur']:.2f} с ({e['kind']}, статус {e['status']})" for e in r["exceeded"]]
            if r["open"]:
                out.append((None, f"{label}: без ответа в срезе лога {len(r['open'])} (конец среза неотличим от зависания)"))
            if not over:
                out.append((None, f"{label}: запросов {r['checked']}, наибольший {r['max']:.2f} с" if r["checked"]
                            else f"{label}: подходящих запросов в логе нет"))
        for e in (x for x in events if x.get("budget") == key):
            seen = True
            if e.get("exceeded"):
                over.append(f"{e.get('what', '?')} {e.get('elapsed', 0):.2f} с" + (f", доказательства {e['evidence']}" if e.get("evidence") else ""))
        if over:
            out.append(("wrong" if fail else None, f"{label}: превышен: " + "; ".join(over)))
            if b["flow"]:
                taken.add(b["flow"])
        elif not seen:
            why = {"feedback": "нужен Measure: video и измеритель кадров (в ядре его пока нет)",
                   "settle": "ожидание успокоения в подготовке не запускалось",
                   "request": "лога эпизода нет"}[b["metric"]]
            out.append(("partial" if fail else None, f"{label}: не измерено ({why})"))
    return out, taken


def bare(route):
    """Имя маршрута без параметров типа: «ModalBottomSheetRoute<void>» → «ModalBottomSheetRoute»."""
    return re.sub(r"<.*>$", "", route)


BACK_RE = re.compile(r"возврат (BACK|Назад) → (\S+)$")


LOOK_RE = re.compile(r"look «([^»]+)» = (yes|no)$")
FILL_RE = re.compile(r"введено(?: «([^»]+)»)? в «([^»]+)»$")


def check_fill(ep, m):
    """(статус, текст) по условию «введено …»: последний шаг fill в это поле (с этим значением, если оно названо)."""
    val, field = m.group(1), m.group(2)
    what = f"«{val}» в «{field}»" if val else f"в «{field}»"
    hit = [s for s in ep if s["tool"] == "fill" and _norm(field) in _norm(str(s["args"].get("field", "")))
           and (val is None or _norm(str(s["args"].get("value", ""))) == _norm(val))]
    if not hit:
        return "partial", f"введено {what}: шага fill нет"
    s = hit[-1]
    f = s.get("fill") or {}
    st, shown = f.get("status"), f"{s['step']}, в поле {f.get('actual')!r}"
    if st == "ok":
        return "ok", f"введено {what}: совпало ({shown})"
    if st == "mismatch":
        # ожидание задано явно (маска, обрезка объявлены автором) - расхождение утверждение теста; иначе - сбой ввода
        return ("wrong" if f.get("asserted") else "weak"), f"введено {what}: в поле не то, ждали {f.get('expect')!r} ({shown})"
    return "weak", f"введено {what}: значение не введено ({st or 'нет данных'}, {shown})"


# вопросы look с детерминированным ответом: ответ глаз - данные рядом, решает признак шага
# вопросы look с детерминированным ответом: ответ глаз - данные рядом, решает признак шага
def det_keyboard(step, run):
    v = step.get("ime_shown")
    return None if v is None else ("yes" if v else "no"), "mInputShown"


DET_LOOK = (("клавиатур", det_keyboard),)


def load_dump(run, step, kind=""):
    """{"w", "h", "nodes": [{label, cls, click, x0, y0, x1, y1}]} или None (прогон до этапа 1, дамп не снят)."""
    shots = [x for x in step.get("shots", []) if kind in x]
    if not run or not shots:
        return None
    p = Path(run) / shots[0]
    p = p.with_name(p.stem + ".ui.json")
    try:
        d = json.loads(p.read_text())
        return d if d.get("nodes") else None
    except Exception:  # noqa: BLE001
        return None


def _norm(s):
    # " / " в подписях узлов дерева (склейка Semantics) и в тексте условия сводится к пробелу
    return " ".join(s.replace("\xa0", " ").replace(" / ", " ").split()).casefold()


def shot_ocr(run, step, kind=""):
    """Текст снимка этого шага (vision_ocr); нет снимка или OCR - пусто."""
    shots = [x for x in step.get("shots", []) if kind in x]
    if not run or not shots:
        return ""
    png = Path(run) / shots[0]
    cached = png.with_name(png.stem + ".ocr.txt")  # кэш: пересверка без vision_ocr (в песочнице он не работает)
    if cached.exists():
        return cached.read_text()
    if not OCR_BIN.exists():
        return ""
    try:
        r = subprocess.run([str(OCR_BIN), str(png)], capture_output=True, text=True, timeout=60)
        text = "\n".join(x["text"] for x in json.loads(r.stdout)["lines"])
    except Exception:  # noqa: BLE001
        return ""
    if text:
        cached.write_text(text)
    return text


RANK = {"wrong": 0, "other": 1, "weak": 2, "partial": 3, "ok": 4}


def worst(*sts):
    return min(sts, key=RANK.get)


def _clause(c):
    """(функция, match) условия плагина или None."""
    for regex, fn in REG.clauses:
        m = re.fullmatch(regex, c)
        if m:
            return fn, m
    return None


SCREEN_RE = re.compile(r"(якорь|на экране|внизу|нет на экране) «([^»]+)»$")
ORDER_RE = re.compile(r"порядок ((?:«[^»]+»(?: → )?){2,})$")
LOG_RE = re.compile(r"(в логе|нет в логе) «([^»]+)»(?: после «([^»]+)»)?$")


def needs_screen(clauses):
    return any(SCREEN_RE.match(c) or ORDER_RE.match(c) for c in clauses)


def needs_bottom(clauses):
    return any(c.startswith("внизу ") for c in clauses)


def needs_log(clauses):
    return any(LOG_RE.match(c) for c in clauses)


def _screen(ep, run, tool):
    """(узлы дерева, текст всех подписей и OCR) снимка обвязки; None - снимка нет."""
    step = next((s for s in reversed(ep) if s["tool"] == tool), None)
    if step is None:
        return None
    dump = load_dump(run, step)
    nodes = dump["nodes"] if dump else []
    labels = [_norm(n["label"].replace(" / ", " ")) for n in nodes if n["label"]]
    ocr = _norm(shot_ocr(run, step))
    return (nodes, labels, ocr) if labels or ocr else None


def _has(screen, text):
    t = _norm(text)
    return any(t in label for label in screen[1]) or t in screen[2]


def check_state(ep, c, run, anchor_ok):
    """(статус, текст) по условию экрана или лога; None - условие не из этих."""
    m = LOG_RE.match(c)
    if m:
        step = next((s for s in reversed(ep) if s["tool"] == "final_log"), None)
        path = Path(run) / step["log"] if step and run else None
        if not path or not path.is_file() or step["rc"] != 0:
            return "partial", f"{c}: лога эпизода нет"
        if not anchor_ok:
            return "partial", f"{c}: не сверено, экран не тот (якорь)"
        text = path.read_text()
        if m.group(3):
            at = text.find(m.group(3))
            if at < 0:
                return "partial", f"{c}: в логе нет отметки «{m.group(3)}»"
            text = text[at:]
        found = m.group(2) in text
        return ("ok" if found == (m.group(1) == "в логе") else "wrong",
                f"{c}: строка {'есть' if found else 'не найдена'} ({step['step']})")
    m, order = SCREEN_RE.match(c), ORDER_RE.match(c)
    if not m and not order:
        return None
    top, bottom = _screen(ep, run, "final"), _screen(ep, run, "bottom")
    kind = m.group(1) if m else "порядок"
    need = bottom if kind == "внизу" else top
    if need is None:
        return "partial", f"{c}: снимка экрана нет"
    if kind == "якорь":
        return ("ok" if _has(top, m.group(2)) else "partial"), f"{c}: {'есть' if _has(top, m.group(2)) else 'нет - не тот экран'}"
    if not anchor_ok:
        return "partial", f"{c}: не сверено, экран не тот (якорь)"
    if order:
        names = re.findall(r"«([^»]+)»", order.group(1))
        ys = []
        for name in names:
            hit = [n["y0"] for n in top[0] if _norm(name) in _norm(n["label"].replace(" / ", " "))]
            if not hit:
                return "partial", f"{c}: «{name}» нет в дереве UI"
            ys.append(min(hit))
        ok = all(a < b for a, b in zip(ys, ys[1:]))
        return ("ok" if ok else "wrong"), f"{c}: y = {ys}"
    text = m.group(2)
    if kind == "нет на экране":
        found = _has(top, text) or (bottom is not None and _has(bottom, text))
        return ("wrong" if found else "ok"), f"{c}: {'есть' if found else 'нет'}"
    found = _has(need, text)
    return ("ok" if found else "wrong"), f"{c}: {'есть' if found else 'не найдено'}"


def check_clauses(ep, clauses, run=None, cache=None):
    """[(статус, текст)] по условиям строки «Сверка:»."""
    res = []
    backs = []  # (шаг, тип, nav) - действия возврата, после которых был pop
    nopop = []  # (шаг, тип) - нажатие возврата без pop
    for s in ep:
        if s["tool"] != "ui" or "nav" not in s:
            continue
        a = s["args"]
        kind = "BACK" if a.get("action") == "key" and str(a.get("arg", "")).upper() == "BACK" else \
            "Назад" if a.get("action") == "tap" and "назад" in str(a.get("arg", "")).lower() else None
        # pop корневого маршрута («pop /») - лишний BACK агента на главной, не возврат с экрана
        pops = [n for n in s["nav"] if ": pop " in n and ": pop / " not in n]
        if kind and any(": pop / " in n for n in s["nav"]):
            res.append(("partial", f"шаг {s['step']}: {kind} снял корневой маршрут (pop /) - лишнее нажатие агента"))
        if kind and pops:
            backs.append((s["step"], kind, pops[0]))
            if len(pops) > 1:
                res.append(("partial", f"шаг {s['step']}: лишние возвраты - одно нажатие {kind} закрыло {len(pops)}: "
                                       f"{'; '.join(pops)}"))
        elif kind and not any(": pop / " in n for n in s["nav"]):
            nopop.append((s["step"], kind, len(backs)))
    has_nav = any("nav" in s for s in ep if s["tool"] == "ui")
    want = [BACK_RE.match(c) for c in clauses if c.startswith("возврат")]
    if want:
        if not has_nav:
            res.append(("partial", "возвраты: в шагах ui нет поля nav (прогон до 03.12) - не сверить"))
        else:
            order = {s["step"]: i for i, s in enumerate(ep)}
            pushes = [(order[s["step"]], n) for s in ep if s["tool"] == "ui" for n in s.get("nav", []) if ": push " in n]
            # экран, открытый действием плагина, - тоже push для предусловия
            for s in ep:
                for fn in REG.pushes:
                    route = fn(s)
                    if route:
                        pushes.append((order[s["step"]], f"Nav[{s['tool']}]: push {route} "))
            for i, m in enumerate(want):
                if m is None:
                    res.append(("partial", "условие возврата не разобрано"))
                    continue
                target = m.group(2)
                # pop самого экрана цели («pop <он сам>») - агент ушёл с него, а не вернулся на него
                gone = [b for b in backs if bare(re.search(r": pop (\S+)", b[2]).group(1)) == target]
                for b in gone:
                    res.append(("partial", f"шаг {b[0]}: {b[1]} закрыл сам экран цели ({target}) - не возврат на него"))
                backs = [b for b in backs if b not in gone]
                if i < len(backs) and target != "/":
                    # предусловие: экран цели открывался в эпизоде до возврата; иначе агент начал не с того экрана
                    before = [n for o, n in pushes if o < order[backs[i][0]] and bare(n.split(": push ", 1)[1].split()[0]) == target]
                    if not before:
                        res.append(("partial", f"возврат {i + 1}: экран {target} до шага {backs[i][0]} не открывался "
                                               "(нет push в ui-шагах) - предусловие не выполнено, часть не засчитана"))
                        continue
                if i >= len(backs):
                    # нажатие нужного типа без pop после последнего засчитанного возврата - дефект,
                    # нажатия нет - агент не дошёл до этой части (частично, повтор)
                    miss = [st for st, k, after in nopop if k == m.group(1) and after >= len(backs)]
                    if miss:
                        res.append(("wrong", f"возврат {i + 1} ({m.group(1)} → {m.group(2)}): шаг {miss[0]} - нажатие без pop"))
                    else:
                        res.append(("partial", f"возврат {i + 1} ({m.group(1)} → {m.group(2)}): нажатия нет - часть не выполнена"))
                    continue
                step, kind, pop = backs[i]
                prev = bare(re.search(r"\(prev: ([^)]*)\)", pop).group(1))
                ok = kind == m.group(1) and prev == m.group(2)
                res.append(("ok" if ok else "wrong", f"возврат {i + 1}: шаг {step} {kind} → `{pop}` (ждали {m.group(1)} → {m.group(2)})"))
            if len(backs) > len(want):
                res.append(("partial", f"лишние возвраты с pop: {', '.join(b[0] for b in backs[len(want):])}"))
    # look засчитывается, только если сделан после первого возврата на последний экран из условий возврата
    # (вопрос относится к экрану, куда вернулись; look до возврата - не тот момент)
    look_from = None
    if want and want[-1] is not None:
        target = want[-1].group(2)
        hit = [st for st, k, pop in backs if bare(re.search(r"\(prev: ([^)]*)\)", pop).group(1)) == target]
        look_from = hit[0] if hit else "нет"
    order = {s["step"]: i for i, s in enumerate(ep)}
    anchor_ok = True
    for c in clauses:
        m = SCREEN_RE.match(c)
        if m and m.group(1) == "якорь":
            anchor_ok &= (check_state(ep, c, run, True) or ("partial",))[0] == "ok"
    for c in clauses:
        if c.startswith("возврат"):
            continue
        state = check_state(ep, c, run, anchor_ok)
        if state:
            res.append(state)
            continue
        m = LOOK_RE.match(c)
        if m:
            q, want_ans = m.group(1).lower(), m.group(2)
            looks = [s for s in ep if s["tool"] == "look" and q in str(s["args"].get("question", "")).lower()]
            early = []
            if look_from is not None:
                early = [s for s in looks if look_from == "нет" or order[s["step"]] < order[look_from]]
                looks = [s for s in looks if s not in early]
            if not looks:
                why = f" (до возврата на экран - шаги {', '.join(s['step'] for s in early)})" if early else ""
                res.append(("partial", f"look «{m.group(1)}»: шага после возврата нет{why}"))
            else:
                det = next((fn for key, fn in [*DET_LOOK, *REG.look_signals] if key in q), None)
                answers, shown = [], []
                for st in looks:
                    eye = st["out"].split()[0] if st["out"] else "?"
                    a, src = det(st, run) if det else (None, "")
                    if a is None:  # прогон до признаков или их нет - ответ глаз
                        answers.append(eye)
                        shown.append(f"{st['step']}={eye}")
                    else:
                        answers.append(a)
                        shown.append(f"{st['step']}={a} ({src}; глаза {eye}{' - РАСХОЖДЕНИЕ' if eye in ('yes', 'no') and eye != a else ''})")
                # не yes/no (глаза разошлись, снимка нет) - ответа нет: не провал, а «сомнительно»;
                # хоть один определённый обратный ответ - провал
                if any(a in ("yes", "no") and a != want_ans for a in answers):
                    status = "wrong"
                else:
                    status = "ok" if all(a == want_ans for a in answers) else "weak"
                res.append((status, f"look «{m.group(1)}»: {', '.join(shown)} (ждали {want_ans})"))
        elif FILL_RE.match(c):
            res.append(check_fill(ep, FILL_RE.match(c)))
        elif _clause(c):
            fn, cm = _clause(c)
            res.append(fn(ep, cm, run, {} if cache is None else cache))
        elif c.startswith("человек:"):
            res.append(("partial", "к человеку: " + c.split(":", 1)[1].strip()))
        else:
            res.append(("partial", f"условие не разобрано: {c}"))
    return res


def episodes(steps):
    """{эпизод: [шаги]}; эпизод - часть номера шага до точки («5», «5-2»)."""
    eps = {}
    for s in steps:
        eps.setdefault(s["step"].rsplit(".", 1)[0], []).append(s)
    return eps


def verify_attempt(ep, it, agent, cache, marks=None, run=None, opts=None):
    """(итог попытки, [заметки]) по шагам одного эпизода. marks - список, куда дописать (шаг, действие, статус, текст)."""
    if agent in (None, "не выполнено агентом"):
        return "не выполнено", []
    for fn in REG.attempt_start:
        fn(ep, cache)
    notes, statuses = [], []
    for idx, s in enumerate(ep):
        act = REG.actions.get(s["tool"])
        if not act or not act.verify:
            continue
        st, note, txt = act.verify(ep, idx, run, cache, opts)
        if marks is not None:
            marks.append((s["step"], s["tool"], st, txt))
        statuses.append(st)
        notes.append(f"{s['step']} {note}")
    for fn in REG.required_checks:
        for st, note in fn(it, ep):
            statuses.append(st)
            notes.append(note)
    bud, taken = budget_checks(ep, it, run)
    for st, note in bud:
        if st:
            statuses.append(st)
        notes.append(note)
    # ветви Flow: их условия проверяются, только если ветвь сработала
    clauses = list(it["clauses"]) + [c for name in sorted(taken) for c in (it.get("flows") or {}).get(name, {}).get("expect", [])]
    for st, txt in check_clauses(ep, clauses, run, cache):
        statuses.append(st)
        notes.append(txt)
    if not statuses:
        notes.append(REG.empty_note)
        return "частично", notes
    if "wrong" in statuses:
        return "fail по правилам", notes
    if "other" in statuses:
        return "иное поведение", notes
    if "weak" in statuses:
        return "сомнительно", notes
    if "partial" in statuses:
        return "частично", notes
    if agent != "pass":
        notes.append(f"правила ok, агент {agent}")
        return "расхождение", notes
    return "подтверждено", notes


def item_final(results):
    """Итог пункта по итогам попыток."""
    if not results or all(r in ("не выполнено", "аномалия среды") for r in results):
        return "аномалия среды" if "аномалия среды" in results else "не выполнено"
    ok, bad = results.count("подтверждено"), results.count("fail по правилам")
    if ok and not bad:
        return "принято"
    if bad >= 2 and not ok:
        return "дефект"
    if results.count("иное поведение") >= 2 and not ok and not bad:
        return "поведение не из задания"
    return "не решено"


def task_opts(task):
    """Параметры сверки из шапки задания (разбирает плагин)."""
    return REG.task_options(Path(task).read_text().split("\n## ", 1)[0])


def load_cache(run):
    """Кэш внешних данных сверки в каталоге прогона (пересверка воспроизводима и без сети)."""
    try:
        return json.loads((Path(run) / REG.cache_file).read_text())
    except Exception:  # noqa: BLE001
        return {}


def save_cache(run, cache, before):
    good = {k: v for k, v in cache.items() if REG.cache_keep(v)}
    if good != before and set(good) >= set(before):
        (Path(run) / REG.cache_file).write_text(json.dumps(good, ensure_ascii=False, indent=1) + "\n")


def verify_run(run, task, write=True, opts=None):
    """{пункт: {"name", "final", "attempts": [(эпизод, агент, итог, [заметки])]}}; пишет verify.md.
    opts - параметры вместо шапки задания (регресс старых прогонов, сделанных по прежней версии задания)."""
    plugins.load()
    items, opts = parse_task(task), opts or task_opts(task)
    eps = episodes(load_jsonl(run / "steps.jsonl"))
    rows = {}
    for v in load_jsonl(run / "verdicts.jsonl"):
        rows.setdefault(v["id"], []).append(v)
    before = load_cache(run)
    cache, out = dict(before), {}
    for iid, it in items.items():
        atts = []
        for v in rows.get(iid, [None]):
            ep_id = (v or {}).get("ep", iid)
            res, notes = verify_attempt(eps.get(ep_id, []), it, v["result"] if v else None, cache, run=run, opts=opts)
            if v and v.get("outcome") == budget.ANOMALY and res == "не выполнено":
                res, notes = "аномалия среды", [(v.get("note") or "")[:300]]   # среда, не приложение: вердикта по МП нет
            atts.append((ep_id, v["result"] if v else "-", res, notes))
        results = [a[2] for a in atts]
        out[iid] = {"name": it["name"], "final": item_final(results), "attempts": atts}
        if out[iid]["final"] == "принято" and results[0] != "подтверждено":
            out[iid]["flaky"] = results.index("подтверждено") + 1   # принято только с этой попытки
    save_cache(run, cache, before)
    if write:
        write_md(run, task, out)
    return out


def mark_run(run, task):
    """Отметки действий в базе успешности по шагам прогона: исход совпал с правилами - ok, исхода нет /
    строка не разобрана - wrong; расхождение и частично - без отметки (решает человек)."""
    plugins.load()
    items, opts = parse_task(task), task_opts(task)
    eps = episodes(load_jsonl(run / "steps.jsonl"))
    cache, marks = load_cache(run), []
    for v in load_jsonl(run / "verdicts.jsonl"):
        if v["id"] in items and v.get("result") != "не выполнено агентом":
            verify_attempt(eps.get(v.get("ep", v["id"]), []), items[v["id"]], v["result"], cache, marks, run=run, opts=opts)
    done = {"ok": 0, "wrong": 0}
    for step, name, st, txt in marks:
        verdict = {"ok": "ok", "weak": "wrong"}.get(st)
        if verdict:
            r = subprocess.run([sys.executable, str(STATS), "mark-run", run.name, step, name, verdict,
                                f"verify.py: {txt[:120]}"], capture_output=True, text=True, timeout=30)
            n = re.search(r"отмечено (\d+)", r.stdout)
            done[verdict] += int(n.group(1)) if n else 0
    names = "/".join(n for n, a in REG.actions.items() if a.verify) or "действий"
    return (f"записей {names} отмечено ok {done['ok']}, wrong {done['wrong']}; шагов {names} {len(marks)}"
            + ("" if sum(done.values()) else " (в базе нет записей с этим прогоном - прогон до связи EMU_RUN?)"))


def summary_line(res):
    cnt = {}
    for iid, r in res.items():
        cnt.setdefault(r["final"], []).append(iid)
    order = ("принято", "дефект", "поведение не из задания", "не решено", "аномалия среды", "не выполнено")
    line = "; ".join(f"{k}: {', '.join(cnt[k])}" for k in order if k in cnt)
    flaky = [f"{iid} (с попытки {r['flaky']})" for iid, r in res.items() if r.get("flaky")]
    return line + (f"; нестабильно: {', '.join(flaky)}" if flaky else "")


def write_md(run, task, res):
    L = [f"# Сверка на правилах: {run.name}", "", f"Задание `{Path(task).name}`. Правила и итог по попыткам - шапка "
         "verify.py. Итог выносят правила, вердикт агента - одно из данных.", "",
         f"**Итог: {summary_line(res)}**", "",
         "| Пункт | Итог | Попытка | Агент | Сверка | Что сверено |", "|---|---|---|---|---|---|"]
    for iid, r in res.items():
        for i, (ep_id, agent, st, notes) in enumerate(r["attempts"]):
            head = f"{iid} {r['name']}".replace("|", "/") if i == 0 else ""
            fin = r["final"] if i == 0 else ""
            L.append(f"| {head} | {fin} | {ep_id} | {agent} | {st} | {'<br>'.join(n.replace('|', '/') for n in notes) or '-'} |")
    (run / "verify.md").write_text("\n".join(L) + "\n")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    run = Path(sys.argv[1])
    task = sys.argv[sys.argv.index("--task") + 1] if "--task" in sys.argv else config.load().default_task
    res = verify_run(run, task)
    if "--mark" in sys.argv:
        print(f"отметки run_stats: {mark_run(run, task)}")
    for iid, r in res.items():
        print(f"{iid}: {r['final']} ({', '.join(a[0] + '=' + a[2] for a in r['attempts'])})")
    print(f"итог: {summary_line(res)}")
    print(f"сверка: {run / 'verify.md'}")


if __name__ == "__main__":
    main()
