#!/usr/bin/env python3
"""База успешности скриптов проверки приложения на эмуляторе (общий для всех скриптов).

Каждый вызов скрипта, подключающего emu_lib.sh, при выходе дописывает строку в
файл stats_file из конфига (ловушка EXIT в emu/lib.sh вызывает `run_stats.py add`). Запись механическая:
скрипт, подкоманда, аргументы, код выхода, секунды, итоговая строка из журнала, кто вёл (EMU_AGENT или
`emu_session.sh up --agent`: claude или имя модели; не указано - unset, это ошибка вызова), цель сессии.

Код выхода говорит только «скрипт отработал». Был ли исход верным (скрипт назвал тот экран,
что на самом деле), отмечает тот, кто сверил: `mark`.

  run_stats.py add <script> <rc> <sec> [args...]      (из emu/lib.sh, вручную не нужен)
  run_stats.py mark <id> ok|wrong|partial [заметка]    исход сверен: верен / неверен / частично
  run_stats.py mark-run <прогон> <шаг> <script> ok|wrong|partial [заметка]
                                                       то же по прогону агента и шагу (verify.py)
  run_stats.py report [--days N] [--agent X]           доля успехов по скрипту и подкоманде, последние сбои
  run_stats.py last [N]                                последние N записей (id для mark)
"""
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tapverdict import config  # noqa: E402


def db():
    return Path(config.load().stats_file)


SECRET_SUBS = {"type"}  # ui.py type: вводимый текст в базу не пишем


def load():
    DB = db()
    if not DB.exists():
        return []
    rows, marks = [], {}
    for line in DB.read_text().splitlines():
        r = json.loads(line)
        if r.get("kind") == "mark":
            marks[r["id"]] = r
        else:
            rows.append(r)
    for r in rows:
        if r["id"] in marks:
            r["verdict"], r["note"] = marks[r["id"]]["verdict"], marks[r["id"]].get("note", "")
    return rows


def append(rec):
    DB = db()
    DB.parent.mkdir(exist_ok=True)
    with open(DB, "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def last_journal_line(script):
    j = Path(os.environ.get("ART", "")) / "journal.txt"
    if not j.is_file():
        return ""
    for line in reversed(j.read_text(errors="replace").splitlines()[-30:]):
        if f" {script}: " in line:
            return line.split(": ", 1)[1][:300]
    return ""


# скрипты без подкоманд: первый аргумент - метка или флаг, в группу отчёта не идёт (свои добавляет адаптер)
NO_SUB = {"screen_state", "app_data", "repo_state", "prep"}


def no_sub():
    return NO_SUB | set(config.load().stats_no_sub)


def cmd_add(script, rc, sec, *args):
    args = list(args)
    sub = args[0] if args else ""
    origin = script
    if script == "emu_session" and sub == "run" and len(args) > 1:  # emu_session.sh run ui.py tap …
        script, args = Path(args[1]).stem, args[2:]
        sub = args[0] if args else ""
    if script in no_sub():
        sub = ""
    if sub in SECRET_SUBS:
        args = [sub, "<скрыто>"]
    rec = {"id": f"{time.strftime('%m%d%H%M%S')}-{os.getpid() % 1000:03d}", "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
           "agent": (os.environ.get("EMU_AGENT") or "unset"), "owner": os.environ.get("OWNER", "")[:8],
           "goal": os.environ.get("EMU_GOAL", ""), "script": script, "sub": sub, "args": args[1:] if sub else args,
           "rc": int(rc), "sec": round(float(sec), 1), "outcome": (last_journal_line(script) or last_journal_line(origin)) if int(rc) else ""}
    if int(rc):
        rec["outcome"] = rec["outcome"] or "(нет строки в журнале)"
    # связь с журналом агента: прогон runs/<время> и шаг steps.jsonl (ставит emu_agent.py)
    if os.environ.get("EMU_RUN"):
        rec["run"], rec["step"] = os.environ["EMU_RUN"], os.environ.get("EMU_STEP", "")
    append(rec)


def cmd_mark(rid, verdict, *note):
    if verdict not in ("ok", "wrong", "partial"):
        sys.exit("verdict: ok|wrong|partial")
    if not any(r["id"] == rid for r in load()):
        sys.exit(f"нет записи {rid}")
    append({"kind": "mark", "id": rid, "verdict": verdict, "note": " ".join(note),
            "ts": time.strftime("%Y-%m-%d %H:%M:%S")})


def cmd_mark_run(run, step, script, verdict, *note):
    """Отметка записей скрипта, вызванных в шаге прогона агента (EMU_RUN/EMU_STEP). Уже отмеченные - не трогает."""
    hits = [r for r in load() if r.get("run") == run and r.get("step") == step and r["script"] == script
            and "verdict" not in r]
    for r in hits:
        cmd_mark(r["id"], verdict, *note)
    print(f"{run} {step} {script}: отмечено {len(hits)}")


def cmd_report(*argv):
    days, agent = 30, None
    a = list(argv)
    while a:
        k = a.pop(0)
        if k == "--days":
            days = int(a.pop(0))
        elif k == "--agent":
            agent = a.pop(0)
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    rows = [r for r in load() if r["ts"] >= since and (agent is None or r["agent"] == agent)]
    if not rows:
        print("записей нет")
        return
    g = defaultdict(list)
    for r in rows:
        g[(r["script"], "" if r["script"] in no_sub() else r["sub"])].append(r)
    print(f"{'скрипт подкоманда':32} вызовов  rc=0   сверено: ok/wrong/part  сек(медиана)")
    for (s, sub), rs in sorted(g.items(), key=lambda kv: -len(kv[1])):
        ok = sum(r["rc"] == 0 for r in rs)
        v = defaultdict(int)
        for r in rs:
            if "verdict" in r:
                v[r["verdict"]] += 1
        secs = sorted(r["sec"] for r in rs)
        print(f"{(s + ' ' + sub)[:32]:32} {len(rs):7} {ok * 100 // len(rs):4}%   {v['ok']:3}/{v['wrong']}/{v['partial']:<14} {secs[len(secs) // 2]:6}")
    unset = sum(r["agent"] == "unset" for r in rows)
    if unset:
        print(f"ВНИМАНИЕ: {unset} вызовов без указания, кто вёл (agent=unset) - задать emu_session.sh up --agent")
    bad = [r for r in rows if r["rc"] or r.get("verdict") == "wrong"][-5:]
    if bad:
        print("последние сбои:")
        for r in bad:
            why = r.get("note") if r.get("verdict") == "wrong" else r["outcome"]
            print(f"  {r['id']} {r['script']} {r['sub']} rc={r['rc']} {r.get('verdict', '')}: {why[:140]}")


def cmd_last(n="10"):
    for r in load()[-int(n):]:
        print(f"{r['id']} {r['agent']:8} {r['script']} {r['sub']} {' '.join(map(str, r['args']))[:60]} rc={r['rc']} "
              f"{r['sec']}s {r.get('verdict', '')}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    {"add": cmd_add, "mark": cmd_mark, "mark-run": cmd_mark_run, "report": cmd_report, "last": cmd_last}[sys.argv[1]](*sys.argv[2:])
