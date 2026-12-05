#!/usr/bin/env bash
# Старт эмулятора проверок из снапшота (config.snapshot) и ожидание готовности приложения.
#   ready.sh [poster.png]
# poster - картинка перед задней камерой (virtualscene, постер table); без него - config.camera_blank, а если и он
# не задан, постер не передаётся и конфиг постеров не меняется.
# Снапшот не перезаписывается (-no-snapshot-save): каждая проверка начинается с одного состояния.
# Конфиг постеров Toren1BD.posters ставится в положение «перед камерой» (копия .orig - один раз),
# вернуть: ready.sh --restore-posters. Замок lock.sh берёт вызывающий.
# Время до готовности печатается в конце (замер старта).
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
PYDIR=$HERE/../tapverdict
cfg_sh=$(python3 "$PYDIR/config.py" --sh) || exit 2
eval "$cfg_sh"
AVD=$CFG_AVD
SNAP=$CFG_SNAPSHOT
SDK=~/Library/Android/sdk
RES=$SDK/emulator/resources/Toren1BD.posters
BLANK=$CFG_CAMERA_BLANK

if [ "${1:-}" = "--restore-posters" ]; then
    [ -f "$RES.orig" ] && cp "$RES.orig" "$RES" && echo "постеры восстановлены"
    exit 0
fi
POSTER= poster_args=()
if [ -n "${1:-$BLANK}" ]; then
POSTER=$(cd "$(dirname "${1:-$BLANK}")" && pwd)/$(basename "${1:-$BLANK}")
poster_args=(-virtualscene-poster "table=$POSTER")

[ -f "$RES.orig" ] || cp "$RES" "$RES.orig"
python3 - "$RES" <<'EOF'
import re, sys
p = sys.argv[1]; s = open(p).read()
s = re.sub(r"(poster table\n(?:.*\n)*?)position [^\n]*\nrotation [^\n]*",
           r"\1position 0 0 -1.8\nrotation 0 0 0", s, count=1)
open(p, "w").write(s)
EOF
fi

t0=$(date +%s)
if $SDK/platform-tools/adb devices | grep -q emulator-5554; then
    $SDK/platform-tools/adb -s emulator-5554 emu kill >/dev/null 2>&1 || true
    while $SDK/platform-tools/adb devices | grep -q emulator-5554; do sleep 1; done
fi
nohup $SDK/emulator/emulator -avd $AVD -snapshot $SNAP -no-snapshot-save \
    -camera-back virtualscene ${poster_args[@]+"${poster_args[@]}"} -no-boot-anim \
    >"${TMPDIR:-/tmp}/emu_ready.log" 2>&1 &
disown
export ANDROID_SERIAL=emulator-5554
$SDK/platform-tools/adb wait-for-device
until [ "$($SDK/platform-tools/adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ]; do sleep 1; done
t1=$(date +%s)
"$PYDIR/ui.py" wait "$CFG_READY_TEXT" --timeout 90 >/dev/null || {
    $SDK/platform-tools/adb shell am start -n "$CFG_PACKAGE/$CFG_ACTIVITY" >/dev/null
    "$PYDIR/ui.py" wait "$CFG_READY_TEXT" --timeout 90 >/dev/null
}
t2=$(date +%s)
echo "эмулятор: $((t1 - t0)) с, приложение готово: $((t2 - t0)) с (снапшот $SNAP, постер $([ -n "$POSTER" ] && basename "$POSTER" || echo нет))"
