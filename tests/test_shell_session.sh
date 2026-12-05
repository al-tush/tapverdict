#!/usr/bin/env bash
# emu/session.sh (git-state, git-changes, up, run, status, down) и emu/ready.sh без эмулятора: adb и emulator -
# заглушки в поддельном HOME, замки и артефакты - временные.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/session_test.XXXXXX") || exit 2
T=$(cd "$T" && pwd)
SLEEPER=
trap '[ -n "$SLEEPER" ] && kill "$SLEEPER" 2>/dev/null; rm -rf "$T"' EXIT

bad=0; total=0; xfail=0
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
known_bug() { # что, ждали, получили: ожидаемый сбой; прошло - пора заменить на check
    total=$((total + 1))
    if [ "$2" = "$3" ]; then echo "НЕ $1: ожидаемый сбой прошёл"; bad=$((bad + 1))
    else xfail=$((xfail + 1)); echo "ожидаемый сбой: $1: ждали «$2», получили «$3»"; fi
}

S=$T/state; APP=$T/app; REPO=$T/repo; SDK=$T/home/Library/Android/sdk
RES=$SDK/emulator/resources/Toren1BD.posters
mkdir -p "$SDK/platform-tools" "$SDK/emulator/resources" "$T/bin" "$S" "$APP" "$REPO" "$T/cwd"
cat > "$T/bin/adb" <<'EOF'
#!/bin/sh
echo "$*" >> "$STATE/calls"
[ "$1" = -s ] && shift 2
case "$*" in
    devices) echo "List of devices attached"; for d in $(cat "$STATE/devices" 2>/dev/null); do printf '%s\tdevice\n' "$d"; done ;;
    "shell getprop sys.boot_completed") echo 1 ;;
    "shell getprop ro.build.version.sdk") echo 34 ;;
    "shell wm size") echo "Physical size: 1000x2000" ;;
    "shell wm density") echo "Physical density: 420" ;;
    "shell settings get system font_scale") cat "$STATE/font" 2>/dev/null || echo 1.0 ;;
    "shell settings get global airplane_mode_on") echo 0 ;;
    "shell settings get secure default_input_method") echo "com.android.adbkeyboard/.AdbIME" ;;
    "shell dumpsys package"*) echo "    versionName=1.2.3" ;;
    "shell dumpsys activity activities") echo "  topResumedActivity=ActivityRecord{2b u0 com.example.demo/.MainActivity t1}" ;;
    "shell ping"*) echo "PING example.com (192.0.2.1) 56(84) bytes of data." ;;
    "forward --list") echo "emulator-0000 tcp:1 tcp:2" ;;
    "exec-out uiautomator dump /dev/tty")
        printf '<?xml version="1.0"?><hierarchy><node text="Items" bounds="[0,0][10,10]" class="a.View"/></hierarchy>' ;;
esac
EOF
chmod +x "$T/bin/adb"
cp "$T/bin/adb" "$SDK/platform-tools/adb"
cat > "$SDK/emulator/emulator" <<'EOF'
#!/bin/sh
printf '%s\n' "$@" > "$STATE/emulator.tmp" && mv "$STATE/emulator.tmp" "$STATE/emulator.args"
EOF
chmod +x "$SDK/emulator/emulator"

config() { # дополнительные аргументы AppConfig
    cat > "$APP/config.py" <<EOF
from tapverdict.config import AppConfig
CONFIG = AppConfig(package="com.example.demo", repo="$REPO", runs_dir="$T/runs", stats_file="$T/stats.jsonl",
                   tasks_dir="$APP/tasks", select_tsv="$APP/select.tsv", default_task="$APP/items.md",
                   etalon="$T/etalon.json", avd="Demo_AVD", snapshot="demo_ready", ready_text="Items"$1)
EOF
}
config ""
unset ANDROID_SDK_ROOT ANDROID_SERIAL CHECK_NAME APP_PKG MP_REPO UI_LOG EMU_AGENT EMU_GOAL EMU_TTL_MIN CLAUDE_CODE_SESSION_ID
export HOME=$T/home PATH="$T/bin:$PATH" STATE=$S CHECK_APP_DIR=$APP EMU_LOCK_DIR=$T/locks EMU_ART=$T/art \
    EMU_OWNER=me PYTHONDONTWRITEBYTECODE=1 GIT_CONFIG_NOSYSTEM=1
SESSION=$ROOT/emu/session.sh
g() { git -C "$REPO" -c user.name=t -c user.email=t@example.com -c commit.gpgsign=false -c core.hooksPath=/dev/null "$@"; }

# --- git-state и git-changes: только чтение репозитория, без сессии и статистики
git init -q "$REPO" || exit 2
mkdir -p "$REPO/android"
for f in pubspec.lock android/gradle.properties main.dart other.dart old.dart back.dart; do echo "$f" > "$REPO/$f"; done
g add -A; g commit -qm init
check "чистое дерево - пустой снимок" "" "$("$SESSION" git-state)"
echo edit >> "$REPO/main.dart"; echo edit >> "$REPO/back.dart"
echo new > "$REPO/новый файл.txt"
g mv old.dart renamed.dart
snap=$("$SESSION" git-state)
check "снимок: путей" 4 "$(grep -c . <<<"$snap")"
check "снимок: статус, хеш, путь" " M	$(g hash-object main.dart)	main.dart" "$(grep 'main.dart$' <<<"$snap")"
check "снимок: путь с пробелом и кириллицей" "??	$(g hash-object "новый файл.txt")	новый файл.txt" "$(grep 'файл' <<<"$snap")"
check "переименование - только новый путь" 0 "$(grep -c '	old.dart$' <<<"$snap")"
printf '%s\n' "$snap" > "$T/before"
check "без изменений после снимка" "" "$("$SESSION" git-changes "$T/before")"
echo more >> "$REPO/main.dart"            # повторная правка изменённого
echo changed >> "$REPO/pubspec.lock"      # файл сборки
echo changed >> "$REPO/android/gradle.properties"
echo changed >> "$REPO/other.dart"
g checkout -q -- back.dart                # откат
out=$("$SESSION" git-changes "$T/before")
check "изменения: сборка первой, пути по алфавиту" "сборка	[не было] → [ M]	android/gradle.properties
сборка	[не было] → [ M]	pubspec.lock
параллельно	[ M] → [нет в status]	back.dart
параллельно	[ M] → [ M]	main.dart
параллельно	[не было] → [ M]	other.dart" "$out"
out=$("$SESSION" git-changes "$T/nofile" 2>&1); check "нет файла снимка" 64 $?
check "git-state не пишет статистику" no "$([ -e "$T/stats.jsonl" ] && echo yes || echo no)"
g reset -q --hard; g clean -qfd

# --- up / run / status / down при запущенном эмуляторе
out=$("$SESSION" status)
has "status без сессии" "сессии нет" "$out"
echo "emulator-0000 usb-device" > "$S/devices"
mkdir -p "$T/art"; echo stale > "$T/art/poster"
out=$("$SESSION" up --goal "demo goal" --agent tester); check "up - код" 0 $?
has "up: предполётная строка" "serial=emulator-0000 api=34 1000x2000/420 font=1.0 app=1.2.3 top=com.example.demo/.MainActivity dns=ok ime=adbkeyboard" "$out"
hasnt "up: без советов" "дальше:" "$out"
hasnt "up: агент указан" "не указан --agent" "$out"
check "up: serial" emulator-0000 "$(cat "$T/art/serial")"
check "up: цель и агент" "demo goal/tester" "$(cat "$T/art/goal")/$(cat "$T/art/agent")"
check "up: замок мой, с целью" "owner=me goal=demo goal" "$(grep -E '^(owner|goal)=' "$T/locks/emulator-0000.d/info" | tr '\n' ' ' | sed 's/ $//')"
check "up: USB-устройство не занято" no "$([ -e "$T/locks/usb-device.d" ] && echo yes || echo no)"
check "up: кеш картинки камеры сброшен" no "$([ -e "$T/art/poster" ] && echo yes || echo no)"
check "up: эмулятор не перезапускался" no "$([ -e "$S/emulator.args" ] && echo yes || echo no)"
echo 1.3 > "$S/font"
out=$(EMU_ART=$T/art_noagent "$SESSION" up)
has "up без --agent - предупреждение" "не указан --agent" "$out"
has "up: масштаб шрифта" "ВНИМАНИЕ: font_scale=1.3" "$out"
rm "$S/font"
out=$(EMU_OWNER=other EMU_ART=$T/art2 "$SESSION" up 2>&1); check "up: эмулятор занят другим" 1 $?
check "занятый: serial не записан" no "$([ -e "$T/art2/serial" ] && echo yes || echo no)"
# перезапуск всегда занимает emulator-5554
"$ROOT/emu/lock.sh" acquire emulator-5554 t >/dev/null
out=$(EMU_OWNER=other EMU_ART=$T/art2 "$SESSION" up --restart 2>&1); check "--restart под чужим замком - отказ" 1 $?
has "--restart: причина" "перезапуск невозможен" "$out"
hasnt "--restart под чужим замком не убивает" "emu kill" "$(cat "$S/calls")"
check "--restart под чужим замком не запускает" no "$([ -e "$S/emulator.args" ] && echo yes || echo no)"
"$ROOT/emu/lock.sh" release emulator-5554
out=$("$SESSION" up --nope 2>&1); check "up: неизвестный аргумент" 1 $?

out=$("$SESSION" run sh -c 'echo "$ANDROID_SERIAL|$ART|$PKG|$ADB|$UI_LOG"; command -v ui.py')
check "run: окружение" "emulator-0000|$T/art|com.example.demo|$SDK/platform-tools/adb|$T/art/ui_log.jsonl
$ROOT/tapverdict/ui.py" "$out"
"$SESSION" run sh -c 'exit 7'; check "run: код команды" 7 $?
out=$(EMU_OWNER=other "$SESSION" run true 2>&1); check "run под чужим замком" 1 $?
out=$("$SESSION" status)
has "status" "serial=emulator-0000 замок=me flutter_run=нет top=com.example.demo/.MainActivity" "$out"

sleep 120 >/dev/null 2>&1 & SLEEPER=$!
echo "$SLEEPER" > "$T/art/pids/flutter_run.pid"
echo edit >> "$REPO/main.dart"; echo edit >> "$REPO/pubspec.lock"
: > "$S/calls"
out=$(EMU_OWNER=other "$SESSION" down 2>&1); check "down чужой сессии - отказ" 1 $?
check "чужой down замок не снял" yes "$([ -d "$T/locks/emulator-0000.d" ] && echo yes || echo no)"
out=$("$SESSION" down); check "down - код" 0 $?
has "down: итог" "down emulator-0000: процессов остановлено 1, forward снято 1, airplane=0, font=1.0, постеры без изменений" "$out"
has "down: git" "изменилось путей с начала сессии: 2 (из них файлов сборки 1), замок снят" "$out"
has "down: список путей" "параллельно	[не было] → [ M]	main.dart" "$out"
hasnt "down без --kill эмулятор не выключает" "emu kill" "$(cat "$S/calls")"
has "down: режим полёта выключен" "airplane-mode disable" "$(cat "$S/calls")"
check "down: процесс остановлен" no "$(kill -0 "$SLEEPER" 2>/dev/null && echo yes || echo no)"
SLEEPER=
check "down: замка и serial нет" "no no" "$([ -e "$T/locks/emulator-0000.d" ] && echo yes || echo no) $([ -e "$T/art/serial" ] && echo yes || echo no)"
g reset -q --hard
"$SESSION" up --agent tester >/dev/null
echo changed > "$RES.orig"; echo other > "$RES"
out=$("$SESSION" down --kill --clean); check "down --kill --clean - код" 0 $?
has "down: постеры восстановлены" "постеры восстановлены" "$out"
check "постеры из копии" changed "$(cat "$RES")"
has "down: git как на старте" "git приложения как на старте" "$out"
has "down --kill" "эмулятор выключен" "$out"
has "down --kill: команда" "-s emulator-0000 emu kill" "$(cat "$S/calls")"
check "down --clean" no "$([ -e "$T/art" ] && echo yes || echo no)"
"$SESSION" up --agent tester >/dev/null; "$SESSION" down >/dev/null
out=$("$SESSION" up)
# НАЙДЕНО: emu/lib.sh подставляет EMU_AGENT из $ART/agent, поэтому новый up без --agent после down
# молча берёт агента прошлой сессии и не предупреждает.
known_bug "up после down без --agent: строк с предупреждением" 1 "$(printf '%s\n' "$out" | grep -c 'не указан --agent')"
"$SESSION" down --clean >/dev/null

# --- ready.sh: запускается из пустого каталога, эмулятор - заглушка
printf 'poster wall\nsize 1 1\nposition 1 1 1\nrotation 1 1 1\nposter table\nsize 2 2\nposition 5 5 5\nrotation 9 9 9\n' > "$RES"
cp "$RES" "$T/posters.initial"; rm -f "$RES.orig"
: > "$S/devices"
ready() { # аргументы ready.sh; значение -virtualscene-poster в $poster
    rm -f "$S/emulator.args"
    out=$(cd "$T/cwd" && TMPDIR=$T "$ROOT/emu/ready.sh" "$@" 2>&1); rc=$?
    local i=0
    while [ ! -f "$S/emulator.args" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
    poster=$(grep '^table=' "$S/emulator.args" 2>/dev/null)
}
echo png > "$T/blank.png"; echo png > "$T/cwd/mine.png"
config ", camera_blank=\"$T/blank.png\""
ready; check "ready - код" 0 $rc
has "ready: итог" "(снапшот demo_ready, постер blank.png)" "$out"
check "без аргумента - camera_blank" "table=$T/blank.png" "$poster"
check "аргументы эмулятора" "-avd Demo_AVD -snapshot demo_ready -no-snapshot-save" "$(head -5 "$S/emulator.args" | tr '\n' ' ' | sed 's/ $//')"
check "постер table перед камерой, остальные не тронуты" "poster wall
size 1 1
position 1 1 1
rotation 1 1 1
poster table
size 2 2
position 0 0 -1.8
rotation 0 0 0" "$(cat "$RES")"
check "копия .orig" "$(cat "$T/posters.initial")" "$(cat "$RES.orig")"
ready mine.png; check "относительный путь постера" "table=$T/cwd/mine.png" "$poster"
check ".orig делается один раз" "$(cat "$T/posters.initial")" "$(cat "$RES.orig")"
out=$("$ROOT/emu/ready.sh" --restore-posters); check "--restore-posters" "постеры восстановлены" "$out"
check "конфиг постеров возвращён" "$(cat "$T/posters.initial")" "$(cat "$RES")"
config ""
ready; check "ready без camera_blank - код" 0 $rc
# НАЙДЕНО: emu/ready.sh, строка POSTER=…: camera_blank по умолчанию пуст, dirname "" = «.», basename "" = «»,
# и эмулятору уходит table=<текущий каталог>/ вместо картинки (или вместо запуска без постера).
known_bug "без camera_blank постером не должен быть каталог" no "$([ -d "${poster#table=}" ] && echo yes || echo no)"

# --- up без запущенного эмулятора: ready.sh поднимает, затем замок на emulator-5554
config ", camera_blank=\"$T/blank.png\""
: > "$S/devices"; rm -f "$S/emulator.args"
out=$("$SESSION" up --agent tester --poster "$T/cwd/mine.png" 2>&1); check "up с подъёмом - код" 0 $?
has "up с подъёмом: предполётная строка" "serial=emulator-5554" "$out"
check "up с подъёмом: замок" "owner=me" "$(head -1 "$T/locks/emulator-5554.d/info")"
has "up --poster передан эмулятору" "table=$T/cwd/mine.png" "$(cat "$S/emulator.args")"
"$SESSION" down --clean >/dev/null

echo "session/ready: проверок $total, не прошло $bad, ожидаемых сбоев $xfail"
[ $bad = 0 ]
