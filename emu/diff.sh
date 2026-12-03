#!/usr/bin/env bash
# Проверка незакоммиченного диффа приложения:
# выбор заданий правилами → agent.py (первое - со сборкой) → verify.py/audit.py (внутри агента) →
# сверка git приложения до/после → итог одной строкой на задание и пути к verify.md / audit.md.
#
#   diff.sh [tasks/<задание>.md ...]      без аргументов - задания по диффу:
#     1) номер задачи (config.branch_task_re) в имени ветки → tasks/<номер>.md, если есть;
#     2) пути `git status` приложения по tasks/select.tsv (первое совпадение; «-» - не влияет на поведение);
#     путь без строки в select.tsv - печатается как «без задания» (решение о задании - за человеком);
#     если он под правилом «!» (влияет на поведение) - «ВНИМАНИЕ без задания», код 1.
#   --dry - только выбор заданий и проверка свежести, без эмулятора (код 1 - задание старше ТЗ или есть
#   путь, влияющий на поведение, без задания).
# Свежесть: строка задания «ТЗ: `<путь в репозитории>` @ <git hash-object>» против текущего файла; не совпало - ВНИМАНИЕ, код 1.
# git приложения: печатаются пути, изменившиеся за прогон; код 1 - только если среди них файл, который переписывает сборка
# (session.sh git-changes), остальное - параллельная работа.
# Запуск вне песочницы (adb, ollama, сборка). Эмулятор - через замок (emu_session.sh внутри агента).
set -uo pipefail
EMU="$(cd "$(dirname "$0")" && pwd)"
PYDIR="$EMU/../tapverdict"
PY=/usr/bin/python3
cfg_sh=$("$PY" "$PYDIR/config.py" --sh) || exit 2
eval "$cfg_sh"
HERE=$CHECK_APP_DIR
MP=$CFG_REPO
RUNS=$CFG_RUNS_DIR
DRY=0; TASKS=(); uncovered=0
for a in "$@"; do [ "$a" = --dry ] && DRY=1 || TASKS+=("$a"); done

if [ ${#TASKS[@]} -eq 0 ]; then
  sel=$("$PY" - "$MP" "$CFG_TASKS_DIR" "$CFG_SELECT_TSV" "$CFG_BRANCH_TASK_RE" <<'PY'
import fnmatch, re, subprocess, sys
from pathlib import Path
mp, tasks_dir, select, task_re = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
rules = [l.split("\t") for l in select.read_text().splitlines() if l.strip() and not l.startswith("#")]
tasks, none, warn = [], [], []
def git(*a):
    return subprocess.run(["git", "-C", mp, "--no-optional-locks", *a], capture_output=True, text=True, check=True).stdout
br = git("branch", "--show-current")
for n in re.findall(task_re, br):
    if (tasks_dir / f"{n}.md").exists():
        tasks.append(f"tasks/{n}.md")
# -z: пути без кавычек и экранирования (кириллица, пробелы); у переименования проверяются оба пути
fields = iter(git("status", "--porcelain", "-uall", "-z").split("\0"))
paths = []
for e in fields:
    if not e:
        continue
    paths.append(e[3:])
    if "R" in e[:2] or "C" in e[:2]:
        old = next(fields)
        if "R" in e[:2]:
            paths.append(old)
for path in paths:
    hit = next((t.strip() for g, t in rules if fnmatch.fnmatch(path, g.strip())), None)
    if hit is None:
        none.append(path)
    elif hit == "!":
        warn.append(path)
    elif hit != "-":
        tasks.append(hit)
for t in dict.fromkeys(tasks):
    print("TASK", t)
for p in none:
    print("NONE", p)
for p in warn:
    print("WARN", p)
PY
) || { echo "выбор заданий не выполнен (git приложения или select.tsv)"; exit 2; }
  while read -r kind val; do
    [ "$kind" = TASK ] && TASKS+=("$val")
    [ "$kind" = NONE ] && echo "без задания: $val"
    [ "$kind" = WARN ] && { echo "ВНИМАНИЕ без задания: $val"; uncovered=$((uncovered + 1)); }
  done <<< "$sel"
fi
not_covered() { echo "не всё проверено: путей без задания, влияющих на поведение, - $uncovered (см. ВНИМАНИЕ выше)"; }
if [ ${#TASKS[@]} -eq 0 ]; then
  [ $uncovered -gt 0 ] && { not_covered; exit 1; }
  echo "заданий по диффу нет"; exit 0
fi
echo "задания: ${TASKS[*]}"
# Свежесть задания: строка «ТЗ: `<путь в репозитории>` @ <git hash-object>» против текущего файла ТЗ (с незакоммиченным)
stale=0
for t in "${TASKS[@]}"; do
  tz=$(grep -m1 -E '^ТЗ: `[^`]+` @ [0-9a-f]{7,40}' "$HERE/$t")
  if [ -z "$tz" ]; then echo "$t: строки «ТЗ:» нет - свежесть задания не проверена"; continue; fi
  path=$(sed -E 's/^ТЗ: `([^`]+)`.*/\1/' <<< "$tz"); want=$(sed -E 's/.* @ ([0-9a-f]+).*/\1/' <<< "$tz")
  have=$(git -C "$MP" hash-object "$path" 2>/dev/null || echo "нет файла")
  if [[ $have != $want* ]]; then
    echo "ВНИМАНИЕ $t: ТЗ $path изменилось после задания (сверено с ${want:0:12}, сейчас ${have:0:12}) - пункты могут ждать старое поведение"
    stale=1
  fi
done
if [ $DRY = 1 ]; then
  [ $uncovered -gt 0 ] && { not_covered; exit 1; }
  exit $stale
fi

before=$(mktemp "${TMPDIR:-/tmp}/check_diff_git.XXXXXX"); trap 'rm -f "$before"' EXIT
MP_REPO="$MP" "$EMU/session.sh" git-state > "$before" || { echo "git приложения: снимок не снят"; exit 2; }
build=--build; rc_all=0
for t in "${TASKS[@]}"; do
  log="$RUNS/check_diff_$(date +%H%M%S).log"
  (cd "$HERE" && "$PY" "$PYDIR/agent.py" --task "$t" $build) > "$log" 2>&1
  rc=$?
  build=  # дерево не меняется - следующие задания на той же сборке (сверка хеша всё равно делается)
  itog=$(grep -m1 '^итог:' "$log" || echo "итог: нет (rc=$rc, см. $log)")
  ver=$(grep -m1 '^сверка:' "$log" | sed 's/^сверка: //')
  echo "$t - $itog; ${ver:-verify.md нет}; ${ver:+${ver%verify.md}audit.md}"
  grep -q 'дефект\|не решено\|не из задания\|не начат' <<< "$itog" && rc_all=1
  [ $rc -ne 0 ] && rc_all=1
done
if ! changes=$(MP_REPO="$MP" "$EMU/session.sh" git-changes "$before"); then
  echo "git приложения: сверка не выполнена"; rc_all=1
elif [ -z "$changes" ]; then
  echo "git приложения: как на старте"
else
  echo "git приложения: изменившиеся за прогон пути"
  echo "$changes"
  if grep -q '^сборка' <<< "$changes"; then
    echo "git приложения: ИЗМЕНЕНЫ файлы, которые переписывает сборка (строки «сборка»)"; rc_all=1
  else
    echo "git приложения: файлы сборки не менялись - считаю параллельной работой"
  fi
fi
[ $uncovered -gt 0 ] && { not_covered; rc_all=1; }
[ $stale = 1 ] && { echo "задание старше ТЗ - итоги пунктов сверять с ТЗ (см. ВНИМАНИЕ выше)"; rc_all=1; }
exit $rc_all
