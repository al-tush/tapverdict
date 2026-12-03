#!/usr/bin/env bash
# Замок эмулятора без эмулятора: adb подменён заглушкой, каталог замков временный. Код 1 - проверка не прошла.
set -u
LOCK=$(cd "$(dirname "$0")/../emu" && pwd)/lock.sh
T=$(mktemp -d "${TMPDIR:-/tmp}/lock_test.XXXXXX") || exit 2
trap 'rm -rf "$T"' EXIT
printf '#!/bin/sh\nprintf "List of devices attached\\nemulator-0000\\tdevice\\n"\n' > "$T/adb"
chmod +x "$T/adb"
export PATH="$T:$PATH" EMU_LOCK_DIR="$T/locks"
bad=0; total=0
check() { # что, ждали, получили
    total=$((total + 1))
    [ "$2" = "$3" ] || { echo "НЕ $1: ждали «$2», получили «$3»"; bad=$((bad + 1)); }
}
check "занять свободный" emulator-0000 "$(EMU_OWNER=a "$LOCK" acquire "" t)"
check "повторно своим" emulator-0000 "$(EMU_OWNER=a "$LOCK" acquire "" t)"
EMU_OWNER=b "$LOCK" acquire "" t >/dev/null 2>&1; check "чужому отказ" 1 $?
EMU_OWNER=b "$LOCK" release emulator-0000 >/dev/null 2>&1; check "чужой не снимает" 1 $?
check "протухший забирается" emulator-0000 "$(EMU_OWNER=b EMU_TTL_MIN=0 "$LOCK" acquire "" t 2>/dev/null)"
EMU_OWNER=b "$LOCK" release >/dev/null; check "после release свободен" emulator-0000 "$(EMU_OWNER=a "$LOCK" acquire "" t)"
echo "замок: проверок $total, не прошло $bad"
[ $bad = 0 ]
