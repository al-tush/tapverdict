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
age() { sed -i.bak 's/^ts=.*/ts=1/' "$EMU_LOCK_DIR/emulator-0000.d/info"; }  # замок «давно не продлевался»
age; EMU_OWNER=a "$LOCK" acquire "" t >/dev/null
EMU_OWNER=b "$LOCK" acquire "" t >/dev/null 2>&1; check "повторный acquire продлевает" 1 $?
age; EMU_OWNER=a "$LOCK" touch emulator-0000
EMU_OWNER=b "$LOCK" acquire "" t >/dev/null 2>&1; check "touch продлевает" 1 $?
EMU_OWNER=b "$LOCK" touch emulator-0000 >/dev/null 2>&1; check "чужой не продлевает" 1 $?
check "touch сохраняет цель" t "$(sed -n 's/^goal=//p' "$EMU_LOCK_DIR/emulator-0000.d/info")"

# --- status, нет устройств, заданный serial, несколько устройств, мьютекс
devs() { # serial...; заглушка adb: эти устройства подключены, плюс одно offline
    { echo '#!/bin/sh'; echo 'echo "List of devices attached"'
      for s in "$@"; do printf 'printf "%s\\tdevice\\n"\n' "$s"; done
      printf 'printf "emulator-9999\\toffline\\n"\n'; } > "$T/adb"
}
row() { "$LOCK" status | awk -v s="$1" '$1==s{$4=""; print}' | tr -s ' ' | sed 's/ $//'; }  # без возраста
rm -rf "$EMU_LOCK_DIR"/*.d
devs emulator-0000 emulator-0002
check "status: свободный" "emulator-0000 free" "$(row emulator-0000)"
check "status: offline не показан" "" "$(row emulator-9999)"
EMU_OWNER=a "$LOCK" acquire "" "two words" >/dev/null
check "status: занят" "emulator-0000 busy a two words" "$(row emulator-0000)"
check "status по умолчанию" "$("$LOCK" status)" "$("$LOCK")"
age; check "status: протух" "emulator-0000 stale a two words" "$(row emulator-0000)"
EMU_OWNER=a "$LOCK" touch
check "touch без serial продлевает свои" "emulator-0000 busy a two words" "$(row emulator-0000)"
EMU_OWNER=b "$LOCK" touch; check "touch без своих замков - код 0" 0 $?
check "занят первый - берётся второй" emulator-0002 "$(EMU_OWNER=b "$LOCK" acquire "" t)"
out=$(EMU_OWNER=c "$LOCK" acquire "" t 2>&1); check "все заняты - код" 1 $?
check "все заняты - кто держит" 2 "$(grep -c ' busy ' <<<"$out")"
EMU_OWNER=c "$LOCK" acquire emulator-0002 t >/dev/null 2>&1; check "заданный занятый - отказ" 1 $?
EMU_OWNER=a "$LOCK" release >/dev/null
check "release без serial: свой снят" no "$([ -d "$EMU_LOCK_DIR/emulator-0000.d" ] && echo yes || echo no)"
check "release без serial: чужой цел" yes "$([ -d "$EMU_LOCK_DIR/emulator-0002.d" ] && echo yes || echo no)"
EMU_OWNER=a "$LOCK" acquire emulator-0000 t >/dev/null
# НАЙДЕНО: lock.sh, release без serial: код выхода - результат проверки последнего замка в цикле; если он чужой,
# свой снят, а код 1. Ожидаемый сбой: пройдёт - заменить на обычный check.
EMU_OWNER=a "$LOCK" release >/dev/null; rc=$?
total=$((total + 1))
if [ $rc = 0 ]; then echo "НЕ release при чужом замке: ожидаемый сбой прошёл"; bad=$((bad + 1))
else echo "ожидаемый сбой: release без serial при чужом замке последним в списке: ждали код 0, получили $rc"; fi
rm -rf "$EMU_LOCK_DIR"/*.d

devs
EMU_OWNER=a "$LOCK" acquire "" t >/dev/null 2>&1; check "нет устройств - код 2" 2 $?
check "status без устройств - только заголовок" 1 "$("$LOCK" status | wc -l | tr -d ' ')"
check "заданный serial без списка устройств" emulator-0004 "$(EMU_OWNER=a "$LOCK" acquire emulator-0004 t)"
check "несколько заданных: первый свободный" emulator-0006 "$(EMU_OWNER=b "$LOCK" acquire "emulator-0004 emulator-0006 " t)"
EMU_OWNER=b "$LOCK" release emulator-0008 >/dev/null 2>&1; check "release незанятого - отказ" 1 $?
check "владелец из CLAUDE_CODE_SESSION_ID" "owner=sess" \
    "$(env -u EMU_OWNER CLAUDE_CODE_SESSION_ID=sess "$LOCK" acquire emulator-0010 t >/dev/null; head -1 "$EMU_LOCK_DIR/emulator-0010.d/info")"
"$LOCK" bogus >/dev/null; check "неизвестная команда" 64 $?

check "мьютекс снят после команд" no "$([ -d "$EMU_LOCK_DIR/.mutex" ] && echo yes || echo no)"
mkdir "$EMU_LOCK_DIR/.mutex"; touch -t 200001010000 "$EMU_LOCK_DIR/.mutex"
check "брошенный мьютекс снимается" emulator-0012 "$(EMU_OWNER=a "$LOCK" acquire emulator-0012 t)"
mkdir "$EMU_LOCK_DIR/.mutex"
( sleep 0.5; rmdir "$EMU_LOCK_DIR/.mutex" ) &
check "занятый мьютекс дожидается" emulator-0014 "$(EMU_OWNER=a "$LOCK" acquire emulator-0014 t)"
wait
mkdir "$EMU_LOCK_DIR/.mutex"
EMU_OWNER=a "$LOCK" acquire emulator-0016 t >/dev/null 2>&1; check "мьютекс не освободился - код 3" 3 $?
check "без мьютекса замок не взят" no "$([ -d "$EMU_LOCK_DIR/emulator-0016.d" ] && echo yes || echo no)"
check "чужой мьютекс не снят" yes "$([ -d "$EMU_LOCK_DIR/.mutex" ] && echo yes || echo no)"
rmdir "$EMU_LOCK_DIR/.mutex"
# одновременный захват протухшего замка: достаётся одному
devs emulator-0000
EMU_OWNER=old "$LOCK" acquire "" t >/dev/null; age
for i in 1 2 3 4 5 6; do EMU_OWNER=p$i "$LOCK" acquire "" t > "$T/par.$i" 2>/dev/null & done
wait
check "гонка за протухший: победитель один" 1 "$(cat "$T"/par.* | grep -c emulator-0000)"
echo "замок: проверок $total, не прошло $bad"
[ $bad = 0 ]
