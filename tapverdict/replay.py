#!/usr/bin/env python3
"""Воспроизвести первый ход модели эпизода по журналу прогона и показать сырой вывод ollama
(content / thinking / tool_calls / done_reason). Так находится: рассуждающий вариант модели, при think=false пишет всё в thinking и упирается в num_predict (пустой ответ).

  replay.py <каталог прогона> <эпизод, напр. 5-3> [--model M] [--think] [--notools] [--n 3]

Промпт собирается как в agent.episode: «Общее», пункт, вывод reset и шагов подготовки пункта
(args.by=обвязка). Только первый ход эпизода (дальше история зависит от ответов). Вне песочницы.
"""
import argparse
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tapverdict import agent as E, config, plugins  # noqa: E402

plugins.load()
ap = argparse.ArgumentParser()
ap.add_argument("run")
ap.add_argument("ep")
ap.add_argument("--task", default=config.load().default_task)
ap.add_argument("--model", default=config.load().model)
ap.add_argument("--think", action="store_true")
ap.add_argument("--notools", action="store_true")
ap.add_argument("--n", type=int, default=1)
ap.add_argument("--num-predict", type=int, default=E.NUM_PREDICT)
a = ap.parse_args()

_, common, items = E.parse_task(a.task)
item = [i for i in items if i["id"] == a.ep.split("-")[0]][0]
st = [json.loads(x) for x in (Path(a.run) / "steps.jsonl").read_text().splitlines() if x.strip()]
st = [s for s in st if s["step"].rsplit(".", 1)[0] == a.ep]
reset = next(s["out"] for s in st if s["tool"] == "reset")
prep = "\n".join(s["out"] for s in st if s["args"].get("by") == "обвязка"
                 and s["tool"] not in ("final", "final_log", "bottom"))  # сняты после вердикта
state = f"Состояние после сброса:\n{reset}"
if prep:
    state += f"\n\nПодготовка пункта (сделала обвязка, повторять не нужно):\n{prep}"
user = f"Общее:\n{common}\n\nПункт {item['id']}: {item['name']}\n{item['body']}\n\n{state}"
msgs = [{"role": "system", "content": E.SYSTEM}, {"role": "user", "content": user}]
body = {"model": a.model, "messages": msgs, "stream": True, "think": a.think,
        "options": {"temperature": 0.1, "num_ctx": 16384, "num_predict": a.num_predict}}
if not a.notools:
    body["tools"] = [{"type": "function", "function": t} for t in E.tools_for(item)]
for k in range(a.n):
    content, thinking, calls, done = "", "", [], {}
    req = urllib.request.Request("http://127.0.0.1:11434/api/chat", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        for line in r:
            j = json.loads(line)
            m = j.get("message", {})
            content += m.get("content", "")
            thinking += m.get("thinking", "") or ""
            calls += m.get("tool_calls") or []
            if j.get("done"):
                done = j
    print(f"#{k + 1} {a.model} think={a.think}: done_reason={done.get('done_reason')} eval={done.get('eval_count')} "
          f"{done.get('total_duration', 0) / 1e9:.1f} с | content {len(content)} | thinking {len(thinking)} | "
          f"calls {json.dumps(calls, ensure_ascii=False)[:200]}")
    if content:
        print("   content:", repr(content[:200]))
    if thinking:
        print("   thinking:", repr(thinking[:200]))
