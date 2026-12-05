#!/usr/bin/env python3
"""Пакет для аудита постфактум: audit.md в каталоге прогона.

  audit.py <каталог прогона> [--task <задание.md>] [--model <модель>] [--no-summary]

Человек проверяет уже вынесенное решение (итог - verify.py). По каждому пункту:
- итог и итоги попыток по правилам (что сверено);
- описание кейса - текст пункта из задания вместе со строкой «Сверка:»;
- снимки ключевых шагов (действия плагинов, screen, look) из runs/<время>/shots/;
- для пунктов не «принято» и для попыток внутри «принято», где агент не pass или правила не «подтверждено», -
  выжимка локальной модели по steps.jsonl: что сделано и что показали инструменты, со ссылками на шаги, без вердикта. Ссылки на шаги, которых нет в попытке, обвязка помечает.
- выборочно один «принято» на прогон (ложное «принято» опаснее ложного «не решено», ложное «принято» не видно):
  выбор по crc32 имени прогона - воспроизводим, от прогона к прогону разный; отмечен в начале audit.md,
  для него тоже выжимка модели.
Модель нужна только для выжимки (ollama, вне песочницы).
"""
import json
import re
import sys
import urllib.request
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tapverdict import config, verify, video  # noqa: E402
from tapverdict.plugins import REG  # noqa: E402

OLLAMA_CHAT = "http://127.0.0.1:11434/api/chat"
SUMMARY_PROMPT = """Ниже - пункт задания проверки мобильного приложения и журнал шагов, которые выполнил агент.
Перескажи по-русски, 3-6 пунктов списка: что агент сделал по порядку и что показали инструменты.
Каждое утверждение - со ссылкой на шаг в виде [шаг N.M]. Не выноси вердикт, не оценивай, прошло ли,
не додумывай того, чего нет в журнале. Если часть пункта не выполнялась - так и напиши."""


def item_bodies(task):
    text = Path(task).read_text()
    out = {}
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        head, _, body = block.partition("\n")
        m = re.match(r"Пункт (\w+):", head)
        if m:
            out[m.group(1)] = body.strip()
    return out


def compact(steps):
    L = []
    for s in steps:
        out = " / ".join(s["out"].strip().splitlines())[:300]
        nav = f" nav: {s['nav']}" if s.get("nav") else ""
        L.append(f"[шаг {s['step']}] {s['tool']} {json.dumps(s['args'], ensure_ascii=False)} rc={s['rc']}: {out}{nav}")
    return "\n".join(L)


def summarize(model, body, steps):
    msgs = [{"role": "user", "content": f"{SUMMARY_PROMPT}\n\nПункт:\n{body}\n\nЖурнал шагов:\n{compact(steps)}"}]
    req = urllib.request.Request(OLLAMA_CHAT, json.dumps({
        "model": model, "messages": msgs, "stream": False, "think": False,
        "options": {"temperature": 0.1, "num_ctx": 16384}}).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        text = json.loads(r.read())["message"]["content"].strip()
    ids = {s["step"] for s in steps}
    bad = sorted({x for x in re.findall(r"шаг (\S+?)\]", text) if x not in ids})
    if bad:
        text += f"\n\n_(обвязка: ссылки на шаги, которых нет в попытке: {', '.join(bad)})_"
    return text


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    run = Path(sys.argv[1])
    arg = lambda k, d: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else d  # noqa: E731
    task = arg("--task", config.load().default_task)
    model = arg("--model", config.load().model)
    res = verify.verify_run(run, task)
    eps = verify.episodes(verify.load_jsonl(run / "steps.jsonl"))
    bodies = item_bodies(task)
    accepted = [iid for iid, r in res.items() if r["final"] == "принято"]
    spot = accepted[zlib.crc32(run.name.encode()) % len(accepted)] if accepted else None
    L = [f"# Пакет аудита: {run.name}", "",
         f"Задание `{Path(task).name}`. Итог вынесен правилами (verify.py, подробно - [verify.md](verify.md)), "
         "без человека. Пакет - для проверки решения постфактум: описание кейса, снимки ключевых шагов, "
         "выжимка модели (без вердикта) для пунктов не «принято».", "",
         f"**Итог: {verify.summary_line(res)}**", ""]
    if spot:
        L += [f"**Выборочная проверка «принято»: пункт {spot}** - сверить снимки и выжимку с заметками правил "
              "(ложное «принято» правилами не ловится).", ""]
    for iid, r in res.items():
        L += [f"## Пункт {iid}: {r['name']} - {r['final']}", "", "Кейс (из задания):", "",
              "\n".join("> " + x for x in bodies.get(iid, "").splitlines()), ""]
        if r["final"] == "не выполнено":
            continue
        for ep_id, agent, st, notes in r["attempts"]:
            steps = eps.get(ep_id, [])
            L += [f"### Попытка {ep_id}: правила - {st}, агент - {agent}", ""]
            L += [f"- {n}" for n in notes] + [""]
            if clips := video.files(run, ep_id):
                L += ["Видео: " + ", ".join(f"[{v}]({v})" for v in clips), ""]
            shots = [(s, p) for s in steps if s["tool"] in ("screen", "look", *REG.actions) for p in s.get("shots", [])]
            if shots:
                L += [" ".join(f'<figure style="display:inline-block;margin:4px"><img src="{p}" width="200">'
                               f'<figcaption>{s["step"]} {s["tool"]} {s["args"].get("code", s["args"].get("question", ""))}'
                               f'</figcaption></figure>' for s, p in shots), ""]
            # выжимка: пункт не «принято», выборочный «принято», и попытка внутри «принято», где агент не pass
            # или правила не «подтверждено» (что там было - видно только из журнала)
            odd = agent != "pass" or st != "подтверждено"
            if (r["final"] != "принято" or iid == spot or odd) and steps and "--no-summary" not in sys.argv:
                try:
                    L += ["Выжимка модели:", "", summarize(model, bodies.get(iid, ""), steps), ""]
                except Exception as e:  # noqa: BLE001
                    L += [f"_выжимка не получена: {e}_", ""]
    (run / "audit.md").write_text("\n".join(L) + "\n")
    print(f"аудит: {run / 'audit.md'}")


if __name__ == "__main__":
    main()
