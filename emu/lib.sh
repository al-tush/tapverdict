# Общая часть скриптов проверки приложения на эмуляторе. Подключается через source, сам не запускается.
# Устройство: $ANDROID_SERIAL, иначе $ART/serial (его пишет session.sh up). Работать можно
# только с устройством под своим замком lock.sh. Артефакты (логи, снимки, метки) - в $ART:
# один каталог на сессию, не $TMPDIR (он разный между вызовами Bash) и не репозиторий
# (в снимках бывают персональные данные). Всё с adb - вне песочницы.

SDK=${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}
ADB=$SDK/platform-tools/adb
EMU_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
CORE_DIR=$(dirname "$EMU_DIR")
PYDIR=$CORE_DIR/tapverdict
# конфиг приложения: CFG_* (каталог адаптера - CHECK_APP_DIR)
cfg_sh=$(python3 "$PYDIR/config.py" --sh) || exit 2
eval "$cfg_sh"
PKG=$CFG_PACKAGE
REPO=$CFG_REPO
EMU_SH=${CFG_LOCK_SCRIPT:-$EMU_DIR/lock.sh}
SCRIPT_NAME=${CHECK_NAME:-$(basename "$0" .sh)}
LOCK_DIR=${EMU_LOCK_DIR:-$HOME/.claude/emulator-locks}
OWNER=${EMU_OWNER:-${CLAUDE_CODE_SESSION_ID:-manual}}
ART=${EMU_ART:-/tmp/emu-runs-$(id -u)/${OWNER:0:8}}
mkdir -p "$ART/marks" "$ART/pids" "$ART/shots"
export UI_LOG=${UI_LOG:-$ART/ui_log.jsonl}

die() { echo "ОШИБКА: $*" >&2; say "ОШИБКА: $*" >/dev/null; exit 1; }

# Итоговая строка скрипта: в вывод и в журнал $ART/journal.txt. Журнал - память между проходами
# и чатами: следующий проход читает его хвост (tail), а не историю диалога.
say() {
    echo "$*"
    printf '%s %s: %s\n' "$(date +%H:%M:%S)" "$SCRIPT_NAME" "$*" >> "$ART/journal.txt"
}

flutter_bin() {
    local v
    v=$(sed -n 's/.*"flutter": *"\([^"]*\)".*/\1/p' "$REPO/.fvmrc")
    echo "$HOME/fvm/versions/$v/bin/flutter"
}

lock_owner() { sed -n 's/^owner=//p' "$LOCK_DIR/$1.d/info" 2>/dev/null; }

# Задаёт SERIAL и экспортирует ANDROID_SERIAL; без своего замка - ошибка.
need_serial() {
    SERIAL=${ANDROID_SERIAL:-$(cat "$ART/serial" 2>/dev/null)}
    [ -n "$SERIAL" ] || die "устройство не выбрано: сначала session.sh up"
    [ "$(lock_owner "$SERIAL")" = "$OWNER" ] || die "замок на $SERIAL не мой (владелец: $(lock_owner "$SERIAL")); session.sh up"
    # продление замка действием; сторонний lock_script может не знать touch
    EMU_OWNER=$OWNER "$EMU_SH" touch "$SERIAL" >/dev/null 2>&1 || true
    export ANDROID_SERIAL=$SERIAL
}

adbs() { "$ADB" -s "$SERIAL" "$@"; }
sh1() { adbs shell "$@" 2>/dev/null | LC_ALL=C tr -d '\r'; }

top_activity() {
    sh1 dumpsys activity activities | sed -n 's/.*topResumedActivity=[^ ]* [^ ]* \([^ }]*\).*/\1/p' | head -1
}
app_pid() { sh1 pidof "$PKG"; }
app_version() { sh1 dumpsys package "$PKG" | sed -n 's/^ *versionName=//p' | head -1; }

pid_alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

strip_ansi() { LC_ALL=C sed -E $'s/\x1b\\[[0-9;]*[A-Za-z]//g'; }
mask_query() { sed -E 's/\?[^ ]+/?<…>/g'; }

# Источник лога приложения: run.log, пока жив flutter run этой сессии, иначе logcat (тег flutter).
log_source() { pid_alive "$ART/pids/flutter_run.pid" && echo runlog || echo logcat; }

# Поставить метку <имя>: дальше log_since <имя> отдаёт только новые строки. В метке и номер строки
# run.log, и время устройства: если flutter run с тех пор остановлен, берётся logcat с этого времени.
log_mark() {
    local lines=-
    [ "$(log_source)" = runlog ] && lines=$(wc -l < "$ART/run.log" | tr -d ' ')
    echo "$lines $(sh1 "date '+%m-%d %H:%M:%S.000'")" > "$ART/marks/$1"
}

# Новые строки лога с метки <имя> (без метки - весь доступный лог), без ANSI.
log_since() {
    local lines=- val=""
    [ -f "$ART/marks/$1" ] && read -r lines val < "$ART/marks/$1"
    if [ "$(log_source)" = runlog ] && [ "$lines" != - ]; then
        tail -n +"$(( lines + 1 ))" "$ART/run.log" | strip_ansi
    elif [ "$(log_source)" = runlog ] && [ ! -f "$ART/marks/$1" ]; then
        strip_ansi < "$ART/run.log"
    elif [ -n "$val" ]; then
        adbs logcat -d -v time -T "$val" -s flutter 2>/dev/null | LC_ALL=C tr -d '\r' | strip_ansi
    else
        adbs logcat -d -v time -s flutter 2>/dev/null | LC_ALL=C tr -d '\r' | strip_ansi
    fi
}

# Строки, по которым видно, что произошло в приложении (контракт лога).
EVENTS_RE=$CFG_EVENTS_RE

# База успешности (stats.py): каждый вызов скрипта при выходе - строка в stats/runs.jsonl.
# Кто вёл вызов: EMU_AGENT, иначе --agent из `session.sh up` ($ART/agent), иначе unset
# (unset - ошибка вызывающего: в отчёте отдельной строкой).
EMU_T0=$(date +%s)
EMU_ARGS=("$@")
export OWNER ART EMU_GOAL=${EMU_GOAL:-$(cat "$ART/goal" 2>/dev/null)} EMU_AGENT=${EMU_AGENT:-$(cat "$ART/agent" 2>/dev/null)}
_emu_stats() {
    local rc=$?
    python3 "$PYDIR/stats.py" add "$SCRIPT_NAME" "$rc" "$(( $(date +%s) - EMU_T0 ))" \
        ${EMU_ARGS[@]+"${EMU_ARGS[@]}"} 2>/dev/null || true
    return $rc
}
trap _emu_stats EXIT
