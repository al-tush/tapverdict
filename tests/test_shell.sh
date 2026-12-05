#!/usr/bin/env bash
# emu/log.sh, emu/screen.sh и emu/diff.sh --dry без эмулятора: adb - заглушка, HOME, замки и артефакты - временные.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/shell_test.XXXXXX") || exit 2
SLEEPER=
trap '[ -n "$SLEEPER" ] && kill "$SLEEPER" 2>/dev/null; rm -rf "$T"' EXIT

line() { # функция из helpers.py и аргументы -> строка лога приложения
    PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -c \
        'import sys; sys.path.insert(0, sys.argv[1]); import helpers; print(getattr(helpers, sys.argv[2])(*sys.argv[3:]))' \
        "$ROOT/tests" "$@"
}

bad=0; total=0
check() { # что, ждали, получили
    total=$((total + 1))
    [ "$2" = "$3" ] || { echo "НЕ $1: ждали «$2», получили «$3»"; bad=$((bad + 1)); }
}
has() { # что, подстрока, текст
    total=$((total + 1))
    case $3 in *"$2"*) ;; *) echo "НЕ $1: нет «$2» в «$3»"; bad=$((bad + 1)) ;; esac
}
hasnt() {
    total=$((total + 1))
    case $3 in *"$2"*) echo "НЕ $1: лишнее «$2» в «$3»"; bad=$((bad + 1)) ;; esac
}

# --- окружение: поддельные HOME/SDK/adb, адаптер, замок своей сессии
S=$T/state; APP=$T/app; REPO=$T/repo
mkdir -p "$T/home/Library/Android/sdk/platform-tools" "$T/bin" "$S" "$APP/tasks" "$REPO" "$T/locks/emulator-0000.d" "$T/art"
cat > "$T/bin/adb" <<'EOF'
#!/bin/sh
echo "$*" >> "$STATE/calls"
[ "$1" = -s ] && shift 2
case "$*" in
    devices) printf 'List of devices attached\nemulator-0000\tdevice\n' ;;
    logcat*) cat "$STATE/logcat" 2>/dev/null ;;
    "shell date"*) echo "01-02 03:04:05.000" ;;
    "shell dumpsys window") echo "  mCurrentFocus=Window{1a u0 com.example.demo/com.example.demo.MainActivity}" ;;
    "shell dumpsys activity activities") echo "  topResumedActivity=ActivityRecord{2b u0 com.example.demo/.MainActivity t1}" ;;
    "shell pidof"*) echo 4242 ;;
    "shell dumpsys package"*) echo "      android.permission.CAMERA: granted=true" ;;
    "shell dumpsys media.camera") printf 'Active Camera Clients:\n[]\n' ;;
    "exec-out screencap -p") printf 'PNGDATA' ;;
    "exec-out uiautomator dump /dev/tty")
        printf '<?xml version="1.0"?><hierarchy><node text="One" bounds="[0,0][10,10]" class="a.View"/><node text="Two" bounds="[0,10][10,20]" class="a.View"/></hierarchy>' ;;
esac
EOF
chmod +x "$T/bin/adb"
cp "$T/bin/adb" "$T/home/Library/Android/sdk/platform-tools/adb"
cat > "$APP/config.py" <<EOF
from tapverdict.config import AppConfig
CONFIG = AppConfig(package="com.example.demo", repo="$REPO", runs_dir="$T/runs", stats_file="$T/stats.jsonl",
                   tasks_dir="$APP/tasks", select_tsv="$APP/tasks/select.tsv", default_task="$APP/tasks/items.md",
                   etalon="$T/etalon.json")
EOF
printf 'owner=me\nts=%s\ngoal=t\n' "$(date +%s)" > "$T/locks/emulator-0000.d/info"
unset ANDROID_SDK_ROOT CHECK_NAME APP_PKG MP_REPO UI_LOG EMU_AGENT EMU_GOAL EMU_TTL_MIN CLAUDE_CODE_SESSION_ID
export HOME=$T/home PATH="$T/bin:$PATH" STATE=$S CHECK_APP_DIR=$APP EMU_LOCK_DIR=$T/locks EMU_ART=$T/art \
    EMU_OWNER=me ANDROID_SERIAL=emulator-0000 PYTHONDONTWRITEBYTECODE=1
LOG=$ROOT/emu/log.sh
SCREEN=$ROOT/emu/screen.sh
DIFF=$ROOT/emu/diff.sh

NAV=$(line nav_line push ListScreen /)
OK_HTTP=$(line http_line response 200 "https://api.example.com/items?token=secret")
BAD_HTTP=$(line http_line response 500 "https://api.example.com/cart")
REQ=$(line http_line request 200 "https://cdn.example.com/a")

# --- log.sh: источник logcat
printf '%s\n' "$NAV" "$OK_HTTP" "$BAD_HTTP" "$REQ" "plain chatter" "Unhandled Exception: boom" > "$S/logcat"
out=$("$LOG" since nomark 2>&1); check "since без метки - код" 1 $?
has "since без метки - сообщение" "нет метки nomark" "$out"
out=$("$LOG" mark); check "mark - код" 0 $?
has "mark из logcat" "метка m: logcat, - 01-02 03:04:05.000" "$out"
: > "$S/calls"
out=$("$LOG" since)
has "logcat с времени метки" "logcat -d -v time -T 01-02 03:04:05.000 -s flutter" "$(cat "$S/calls")"
has "since: счётчики" "с метки m: строк 6, отобрано 5" "$out"
has "since: переход" "$NAV" "$out"
hasnt "since: посторонняя строка отсеяна" "plain chatter" "$out"
hasnt "query замаскирован" "secret" "$out"
has "скрытое значение видно" "?<…>" "$out"
out=$("$LOG" since --all)
has "--all: все строки" "plain chatter" "$out"
out=$("$LOG" since --grep chatter)
has "--grep" "отобрано 1" "$out"
out=$("$LOG" since --all --grep Exception)
has "--all --grep" "отобрано 1" "$out"
out=$("$LOG" since --max 2)
has "--max: пометка" "показаны последние 2" "$out"
check "--max: строк в выводе" 3 "$(grep -c . <<<"$out")"
has "--max: именно последние" "Exception: boom" "$out"
long=$(printf 'x%.0s' $(seq 1 300))
echo "Exception $long?k=secret tail" > "$S/logcat"
check "обрезка до 200" 200 "$("$LOG" since | tail -1 | awk '{print length}')"
out=$("$LOG" since --full)
has "--full: без обрезки" "$long" "$out"
hasnt "--full: скрытое остаётся скрытым" "secret" "$out"

printf '%s\n' "$NAV" "$OK_HTTP" "$BAD_HTTP" "$REQ" "$REQ" "plain chatter" "Unhandled Exception: boom" > "$S/logcat"
out=$("$LOG" count chatter,cdn,absent)
check "count" "     1  chatter
     2  cdn
     0  absent" "$out"
out=$("$LOG" hosts | awk '{print $1, $2}')
check "hosts: только запросы" "2 https://cdn.example.com" "$out"
out=$("$LOG" errors)
has "errors: 500" "Status: 500" "$out"
has "errors: исключение" "Exception: boom" "$out"
hasnt "errors: 200 не ошибка" "Status: 200" "$out"
out=$("$LOG" bogus); check "неизвестная команда" 64 $?
out=$("$LOG" since --nope 2>&1); check "неизвестный аргумент" 1 $?
out=$(EMU_OWNER=other "$LOG" errors 2>&1); check "чужой замок - отказ" 1 $?
has "чужой замок - сообщение" "не мой" "$out"
out=$(ANDROID_SERIAL= "$LOG" errors 2>&1); check "нет устройства" 1 $?
has "нет устройства - сообщение" "устройство не выбрано" "$out"
echo emulator-0000 > "$T/art/serial"
out=$(ANDROID_SERIAL= "$LOG" count chatter); check "serial из ART" "     1  chatter" "$out"
sed -i.bak 's/^ts=.*/ts=1/' "$T/locks/emulator-0000.d/info"
"$LOG" count chatter >/dev/null
check "действие продлевает замок" 0 "$(grep -c '^ts=1$' "$T/locks/emulator-0000.d/info")"
has "вызов записан в статистику" '"script": "log_slice"' "$(cat "$T/stats.jsonl")"

# --- log.sh: источник run.log (жив flutter run сессии)
sleep 120 >/dev/null 2>&1 & SLEEPER=$!
mkdir -p "$T/art/pids"; echo "$SLEEPER" > "$T/art/pids/flutter_run.pid"
printf 'before mark\n' > "$T/art/run.log"
out=$("$LOG" mark r)
has "метка run.log - номер строки" "метка r: runlog, 1 " "$out"
printf '\033[32mafter mark\033[0m\n' >> "$T/art/run.log"
out=$("$LOG" since r --all)
check "run.log с метки, без ANSI" "с метки r: строк 1, отобрано 1
after mark" "$out"
check "без --since - весь run.log" "     2  mark" "$("$LOG" count mark)"
check "--since метка" "     1  mark" "$("$LOG" count mark --since r)"
kill "$SLEEPER" 2>/dev/null; wait "$SLEEPER" 2>/dev/null; SLEEPER=
echo "from logcat" > "$S/logcat"; : > "$S/calls"
out=$("$LOG" since r --all)
has "flutter run остановлен - logcat" "from logcat" "$out"
has "logcat с времени той же метки" "-T 01-02 03:04:05.000" "$(cat "$S/calls")"
rm -f "$T/art/pids/flutter_run.pid" "$T/art/marks/"*

# --- screen.sh
printf '%s\n' "$NAV" "$OK_HTTP" "$BAD_HTTP" "plain chatter" > "$S/logcat"
out=$("$SCREEN"); check "screen - код" 0 $?
check "первый вызов: только окно" "top=com.example.demo/.MainActivity focus=com.example.demo/com.example.demo.MainActivity pid=4242" "$out"
out=$("$SCREEN")
has "второй вызов: события" "события с прошлого вызова: 2" "$out"
has "событие: переход" "$NAV" "$out"
has "событие: 500" "Status: 500" "$out"
hasnt "2xx - шум" "Status: 200" "$out"
echo "plain chatter" > "$S/logcat"
has "событий нет" "событий с прошлого вызова нет" "$("$SCREEN")"
out=$("$SCREEN" --dump --max 1)
has "--dump: число элементов" "дамп: 2 элементов" "$out"
has "--dump: первый" "0 | One" "$out"
hasnt "--dump: --max" "1 | Two" "$out"
out=$("$SCREEN" first --shot)
has "--shot: путь с номером и меткой" "снимок: $T/art/shots/000_first.png" "$out"
out=$("$SCREEN" --shot)
has "--shot: следующий номер" "001_state.png" "$out"
check "--shot: содержимое" PNGDATA "$(cat "$T/art/shots/000_first.png")"
out=$("$SCREEN" --cam)
has "--cam" "камера: android.permission.CAMERA: granted=true; открыта сейчас: нет" "$out"
out=$("$SCREEN" --nope 2>&1); check "screen: неизвестный аргумент" 1 $?
# --ocr: vision_ocr в свежем клоне не собран, поэтому копия ядра с заглушкой
mkdir -p "$T/core"; cp -R "$ROOT/emu" "$ROOT/tapverdict" "$T/core/"; rm -f "$T/core/emu/vision_ocr"
out=$("$T/core/emu/screen.sh" --ocr 2>&1); check "--ocr без бинарника - ошибка" 1 $?
cat > "$T/core/emu/vision_ocr" <<'EOF'
#!/bin/sh
echo '{"lines":[{"text":"low","x":0,"y":100},{"text":"right","x":50,"y":12},{"text":"left","x":0,"y":10}]}'
EOF
chmod +x "$T/core/emu/vision_ocr"
out=$("$T/core/emu/screen.sh" --ocr)
has "--ocr: строки сверху вниз, слева направо" "OCR: 2 строк
  left | right
  low" "$out"

# --- diff.sh --dry
g() { git -C "$REPO" -c user.name=t -c user.email=t@example.com -c commit.gpgsign=false -c core.hooksPath=/dev/null "$@"; }
export GIT_CONFIG_NOSYSTEM=1
git init -q "$REPO" || exit 2
mkdir -p "$REPO/lib/cart" "$REPO/docs" "$REPO/core"
echo spec > "$REPO/docs/spec.md"; echo a > "$REPO/lib/cart/a.dart"; echo b > "$REPO/core/b.dart"
g add -A; g commit -qm init; g checkout -qb feature/ABC-12-demo
printf 'lib/cart/*\ttasks/cart.md\ndocs/*\t-\ncore/*\t!\n# комментарий\n' > "$APP/tasks/select.tsv"
echo "# Cart" > "$APP/tasks/cart.md"
dry() { out=$("$DIFF" --dry "$@" 2>&1); rc=$?; }
reset_repo() { g reset -q --hard; g clean -qfd; }

dry; check "чисто - код" 0 $rc; check "чисто" "заданий по диффу нет" "$out"
echo x >> "$REPO/lib/cart/a.dart"
dry; check "задание по пути - код" 0 $rc
has "задание по пути" "задания: tasks/cart.md" "$out"
has "без строки ТЗ" "свежесть задания не проверена" "$out"
reset_repo; echo x >> "$REPO/docs/spec.md"
dry; check "«-»: код" 0 $rc; check "«-» не влияет" "заданий по диффу нет" "$out"
reset_repo; echo x > "$REPO/new file.txt"
dry; check "путь вне select - код" 0 $rc; has "путь вне select" "без задания: new file.txt" "$out"
reset_repo; echo x >> "$REPO/core/b.dart"
dry; check "«!» - код" 1 $rc
has "«!» - предупреждение" "ВНИМАНИЕ без задания: core/b.dart" "$out"
has "«!» - итог" "путей без задания, влияющих на поведение, - 1" "$out"
echo x >> "$REPO/lib/cart/a.dart"
dry; check "задание и «!» - код" 1 $rc; has "задание и «!»" "задания: tasks/cart.md" "$out"
reset_repo; g mv core/b.dart "docs/перенос.dart"
dry; check "переименование: старый путь тоже проверяется" 1 $rc
has "переименование: старый путь" "ВНИМАНИЕ без задания: core/b.dart" "$out"
reset_repo; echo "# T" > "$APP/tasks/ABC-12.md"; echo x >> "$REPO/lib/cart/a.dart"
dry; has "номер из ветки - первым, без повторов" "задания: tasks/ABC-12.md tasks/cart.md" "$out"
rm "$APP/tasks/ABC-12.md"

hash=$(g hash-object docs/spec.md)
printf '# Cart\nТЗ: `docs/spec.md` @ %s\n' "${hash:0:10}" > "$APP/tasks/cart.md"
dry; check "свежее задание - код" 0 $rc; hasnt "свежее задание" "ВНИМАНИЕ" "$out"
echo changed >> "$REPO/docs/spec.md"
dry; check "ТЗ изменилось - код" 1 $rc; has "ТЗ изменилось" "ТЗ docs/spec.md изменилось" "$out"
dry tasks/cart.md; check "задание аргументом - свежесть тоже" 1 $rc
rm "$REPO/docs/spec.md"
dry tasks/cart.md; has "файла ТЗ нет" "сейчас нет файла" "$out"
reset_repo; echo x >> "$REPO/core/b.dart"
dry tasks/cart.md; check "задания аргументом: дифф не разбирается" 0 $rc; hasnt "без ВНИМАНИЕ" "core/b.dart" "$out"
rm "$APP/tasks/select.tsv"
dry; check "нет select.tsv" 2 $rc; has "нет select.tsv - сообщение" "выбор заданий не выполнен" "$out"

echo "log/screen/diff: проверок $total, не прошло $bad"
[ $bad = 0 ]
