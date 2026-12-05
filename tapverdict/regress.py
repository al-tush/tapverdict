#!/usr/bin/env python3
"""Регресс сверщика: итоги verify.py по накопленным прогонам против эталона.

  regress.py            пересверить прогоны из эталона (без записи verify.md), diff итогов; код 1 - есть разница
  regress.py --init     собрать эталон из verify.md прогонов (таблица: пункт, итог, попытка, сверка)
  regress.py --accept <прогон> [<пункт> ...]   принять новые итоги прогона (или пунктов) в эталон -
                               только после разбора разницы по журналу и снимкам

Эталон - файл etalon из конфига: {прогон: {пункт: {"final", "attempts": {эпизод: итог}}}}. Поправки к verify.md (поле "why")
и параметры старых прогонов задаёт адаптер.
Внешние данные - из кэша в каталоге прогона (пишет verify.py при первой сверке). Запускать после каждой правки verify.py.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tapverdict import config, plugins, verify  # noqa: E402
from tapverdict.plugins import REG  # noqa: E402


def paths():
    c = config.load()
    return Path(c.runs_dir), Path(c.etalon), c.default_task


def parse_md(p):
    """{пункт: {"final", "attempts": {эпизод: итог}}} из таблицы verify.md."""
    out, cur = {}, None
    for line in p.read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 6 or not line.startswith("|") or cells[0] in ("Пункт", "---"):
            continue
        if cells[0]:
            cur = cells[0].split()[0]
            out[cur] = {"final": cells[1], "attempts": {}}
        if cur:
            out[cur]["attempts"][cells[2]] = cells[4]
    return out


def init():
    RUNS, ETALON, _ = paths()
    et = {}
    for md in sorted(RUNS.glob("*/verify.md")):
        rows = parse_md(md)
        if not rows:
            continue
        run = md.parent.name
        for (r, iid), fix in REG.regress_fix.items():
            if r == run:
                rows[iid] = fix
        et[run] = rows
    ETALON.parent.mkdir(exist_ok=True)
    ETALON.write_text(json.dumps(et, ensure_ascii=False, indent=1) + "\n")
    print(f"эталон: {len(et)} прогонов, {sum(len(v) for v in et.values())} пунктов → {ETALON}")


def current(run, et_run=None):
    RUNS, _, task = paths()
    opts = (et_run or {}).get("_opts") or REG.regress_opts(run)
    res = verify.verify_run(RUNS / run, task, write=False, opts=opts)
    return {iid: {"final": r["final"], "attempts": {a[0]: a[2] for a in r["attempts"]}, "notes":
                  {a[0]: a[3] for a in r["attempts"]}} for iid, r in res.items()}


def main():
    plugins.load()
    RUNS, ETALON, _ = paths()
    if "--init" in sys.argv:
        return init()
    et = json.loads(ETALON.read_text())
    if "--accept" in sys.argv:
        i = sys.argv.index("--accept")
        run, only = sys.argv[i + 1], sys.argv[i + 2:]
        cur = current(run, et.get(run))
        for iid, r in cur.items():
            if not only or iid in only:
                et.setdefault(run, {})[iid] = {"final": r["final"], "attempts": r["attempts"]}
        ETALON.write_text(json.dumps(et, ensure_ascii=False, indent=1) + "\n")
        print(f"принято в эталон: {run} {', '.join(only) or 'все пункты'}")
        return
    diffs = 0
    for run, items in et.items():
        if not (RUNS / run).is_dir():
            print(f"{run}: каталога прогона нет")
            continue
        cur = current(run, items)
        for iid, want in items.items():
            if iid.startswith("_"):
                continue
            got = cur.get(iid)
            if not got:  # пункт прежней версии задания (напр. «5» до деления на 5a-5d) - не сверяется
                continue
            bad = [f"{ep}: {st} → {got['attempts'].get(ep, '-')}" for ep, st in want["attempts"].items()
                   if got["attempts"].get(ep) != st]
            if got["final"] != want["final"] or bad:
                diffs += 1
                print(f"{run} {iid}: итог {want['final']} → {got['final']}" + (f"; попытки {'; '.join(bad)}" if bad else ""))
                for ep in [b.split(":")[0] for b in bad]:
                    for n in got["notes"].get(ep, [])[:4]:
                        n = re.sub(r"\s+", " ", n)
                        print(f"    {ep}: {n[:220]}")
    print(f"регресс: прогонов {len(et)}, пунктов с разницей {diffs}")
    sys.exit(1 if diffs else 0)


if __name__ == "__main__":
    main()
