#!/usr/bin/env python3
"""Таблицы для ядра сверщика на синтетических данных: признак клавиатуры, check_clauses (возвраты,
предусловие, look до/после возврата), item_final (сочетания итогов попыток).

  verify_table.py [-v]     код 1 - хоть одна строка дала не тот статус; -v - печатать все строки

Без сети, эмулятора и адаптера.
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tapverdict"))
from tapverdict.plugins import REG  # noqa: E402

sys.modules.pop("verify", None)
from tapverdict import verify  # noqa: E402

sys.modules["verify"] = verify
REG.pushes.append(lambda s: s["out"] if s["tool"] == "probe" else None)

# признак клавиатуры по mInputShown
LOOK_CASES = [
    ("клавиатура", None, True, "yes"),
    ("клавиатура", None, False, "no"),
    ("клавиатура", None, None, None),  # прогон до признака
]


def look_cases():
    from verify import det_keyboard
    bad = 0
    for q, _, ime, want in LOOK_CASES:
        got = det_keyboard({"ime_shown": ime}, None)[0]
        bad += got != want
        if got != want or "-v" in sys.argv:
            print(f"{'ok ' if got == want else 'НЕ '} look {q}: ждали {want}, получили {got}")
    return bad

# --- условия «Сверка:» (check_clauses) на синтетических шагах эпизода ---
def nav(action, route, prev, tag="home"):
    return f"Nav[{tag}]: {action} {route} (prev: {prev})"


def ui(action, arg, *navs):
    return {"tool": "ui", "args": {"action": action, "arg": arg}, "out": "", "nav": list(navs)}


def back(*navs):
    return ui("key", "BACK", *navs)


def look(q, ans):
    return {"tool": "look", "args": {"question": q}, "out": f"{ans} (глаза); снимок x"}


def probe_step(route):
    return {"tool": "probe", "args": {}, "out": route}


POP_HOME = nav("pop", "ItemScreen", "/")
POP_LIST = nav("pop", "ItemScreen", "ListScreen")
TO_LIST = ui("tap", "Открыть список", nav("push", "ListScreen", "/"))
B_HOME, B_LIST = "возврат BACK → /", "возврат BACK → ListScreen"
NO_KBD = "look «клавиатура» = no"
KBD = "Видна ли экранная клавиатура?"

# (шаги, условия, статусы по порядку, что проверяет)
CLAUSE_CASES = [
    ([look(KBD, "?")], [NO_KBD], ["weak"], "look: глаза разошлись - не провал"),
    ([look(KBD, "?"), look(KBD, "yes")], [NO_KBD], ["wrong"], "look: «?» и обратный ответ - провал"),
    ([look(KBD, "?"), look(KBD, "no")], [NO_KBD], ["weak"], "look: «?» и нужный ответ - не подтверждено"),
    ([back(POP_HOME)], [B_HOME], ["ok"], "возврат: верный pop"),
    ([ui("tap", "Назад", POP_HOME)], ["возврат Назад → /"], ["ok"], "возврат кнопкой «Назад»"),
    ([back(POP_LIST)], [B_HOME], ["wrong"], "возврат не на тот экран"),
    ([back(POP_HOME)], ["возврат Назад → /"], ["wrong"], "возврат не тем нажатием"),
    ([back(nav("pop", "/", "-", "root"))], [B_HOME], ["partial", "partial"], "pop «/» - не возврат"),
    ([TO_LIST, back(nav("pop", "ListScreen", "/"))], [B_LIST], ["partial", "partial"], "pop самого экрана цели"),
    ([back(POP_LIST)], [B_LIST], ["partial"], "нет push экрана цели до возврата"),
    ([back(POP_LIST), TO_LIST], [B_LIST], ["partial"], "push экрана цели только после возврата"),
    ([TO_LIST, back(POP_LIST)], [B_LIST], ["ok"], "push экрана цели до возврата"),
    ([probe_step("ModalBottomSheetRoute"), back(nav("pop", "ItemScreen", "ModalBottomSheetRoute<void>"))],
     ["возврат BACK → ModalBottomSheetRoute"], ["ok"], "предусловие по маршруту действия плагина"),
    ([back()], [B_HOME], ["wrong"], "нажатие без pop"),
    ([ui("tap", "Другое")], [B_HOME], ["partial"], "нажатия возврата нет"),
    ([{"tool": "ui", "args": {"action": "key", "arg": "BACK"}, "out": ""}], [B_HOME], ["partial"], "прогон без поля nav"),
    ([back(POP_HOME), back(POP_HOME)], [B_HOME], ["ok", "partial"], "лишний возврат"),
    ([TO_LIST, look(KBD, "yes"), back(POP_LIST), look(KBD, "no")], [B_LIST, NO_KBD], ["ok", "ok"],
     "look до и после возврата - считается после"),
    ([TO_LIST, look(KBD, "no"), back(POP_LIST), look(KBD, "yes")], [B_LIST, NO_KBD], ["ok", "wrong"],
     "look после возврата с другим ответом"),
    ([TO_LIST, look(KBD, "no"), back(POP_LIST)], [B_LIST, NO_KBD], ["ok", "partial"], "look только до возврата"),
    ([TO_LIST, look(KBD, "no")], [B_LIST, NO_KBD], ["partial", "partial"], "возврата не было - look не засчитан"),
    ([], ["человек: вид перехода"], ["partial"], "к человеку"),
    ([], ["что-то ещё"], ["partial"], "условие не разобрано"),
]

OK, FAIL, OTHER, WEAK_, PART, DIFF, SKIP = ("подтверждено", "fail по правилам", "иное поведение", "сомнительно",
                                           "частично", "расхождение", "не выполнено")

# (итоги попыток, итог пункта) - сочетания из шапки verify.py
FINAL_CASES = [
    ([], "не выполнено"),
    ([SKIP], "не выполнено"),
    ([OK], "принято"),
    ([SKIP, OK], "принято"),
    ([DIFF, OK], "принято"),
    ([WEAK_, OK], "принято"),
    ([PART, OK], "принято"),
    ([OTHER, OTHER, OK], "принято"),
    ([FAIL, OK], "не решено"),
    ([FAIL, FAIL, OK], "не решено"),
    ([FAIL], "не решено"),
    ([FAIL, FAIL], "дефект"),
    ([FAIL, PART, FAIL], "дефект"),
    ([OTHER, FAIL, FAIL], "дефект"),
    ([OTHER], "не решено"),
    ([OTHER, OTHER], "поведение не из задания"),
    ([OTHER, WEAK_, OTHER], "поведение не из задания"),
    ([OTHER, OTHER, FAIL], "не решено"),
    ([DIFF, DIFF, DIFF], "не решено"),
    ([PART, WEAK_], "не решено"),
]


def clause_cases():
    from verify import check_clauses
    bad = 0
    for steps, clauses, want, what in CLAUSE_CASES:
        ep = [{**s, "step": f"x.{i}"} for i, s in enumerate(steps, 1)]
        res = check_clauses(ep, clauses)
        got = [st for st, _ in res]
        bad += got != want
        if got != want or "-v" in sys.argv:
            print(f"{'ok ' if got == want else 'НЕ '} сверка: {what:45} ждали {want} получили {got} | {res}")
    return bad


def state_cases():
    """Условия экрана и лога: снимок, дерево и лог эпизода - во временном каталоге."""
    run = Path(tempfile.mkdtemp())
    node = lambda label, y: {"label": label, "cls": "View", "click": False, "x0": 0, "y0": y, "x1": 9, "y1": y + 5}
    for name, labels in (("top", [("Заголовок", 10), ("Первый / блок", 100), ("Второй", 200)]), ("low", [("Хвост", 50)])):
        (run / f"{name}.png").write_bytes(b"")
        (run / f"{name}.ocr.txt").write_text("")
        (run / f"{name}.ui.json").write_text(json.dumps({"w": 9, "h": 900, "nodes": [node(*x) for x in labels]}))
    (run / "ep.log").write_text("status=500 done")
    ep = [{"step": "x.1", "tool": "final", "args": {}, "out": "", "rc": 0, "shots": ["top.png"]},
          {"step": "x.2", "tool": "bottom", "args": {}, "out": "", "rc": 0, "shots": ["low.png"]},
          {"step": "x.3", "tool": "final_log", "args": {}, "out": "", "rc": 0, "log": "ep.log"}]
    cases = [
        (["на экране «первый блок»", "на экране «Хвост»"], ["ok", "wrong"]),
        (["внизу «Хвост»", "нет на экране «Хвост»", "нет на экране «Третий»"], ["ok", "wrong", "ok"]),
        (["порядок «Первый» → «Второй»", "порядок «Второй» → «Первый»", "порядок «Первый» → «Нет»"], ["ok", "wrong", "partial"]),
        (["якорь «Другой экран»", "нет на экране «Третий»"], ["partial", "partial"]),
        (["в логе «status=500»", "нет в логе «status=500»", "в логе «status=0»"], ["ok", "wrong", "wrong"]),
        (["в логе «done» после «status»", "нет в логе «status» после «done»", "в логе «done» после «нет такой»"], ["ok", "ok", "partial"]),
        (["якорь «Другой экран»", "нет в логе «status=500»"], ["partial", "partial"]),
    ]
    bad = 0
    for clauses, want in cases:
        got = [st for st, _ in verify.check_clauses(ep, clauses, run)]
        bad += got != want
        if got != want or "-v" in sys.argv:
            print(f"{'ok ' if got == want else 'НЕ '} экран/лог {clauses}: ждали {want}, получили {got}")
    shutil.rmtree(run)
    return bad, len(cases)


def final_cases():
    from verify import item_final
    bad = 0
    for atts, want in FINAL_CASES:
        got = item_final(atts)
        bad += got != want
        if got != want or "-v" in sys.argv:
            print(f"{'ok ' if got == want else 'НЕ '} итог пункта {atts}: ждали {want}, получили {got}")
    return bad


def main():
    state_bad, state_total = state_cases()
    bad = look_cases() + clause_cases() + final_cases() + state_bad
    total = len(LOOK_CASES) + len(CLAUSE_CASES) + len(FINAL_CASES) + state_total
    print(f"таблица ядра (look + сверка + экран и лог + итог пункта): строк {total}, не тот статус {bad}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
