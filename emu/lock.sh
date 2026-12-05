#!/usr/bin/env bash
# Добровольные замки на Android-эмуляторы между сессиями чата.
#   lock.sh status                      — таблица: устройство, кто держит, с какого времени, зачем
#   lock.sh acquire [serial] ["цель"]    — занять свободный (или указанный) эмулятор; печатает serial
#   lock.sh release [serial]             — снять замок (без serial — все свои)
#   lock.sh touch [serial]               — продлить свой замок (без serial — все свои); повторный acquire
#                                          владельцем и каждый скрипт ядра с устройством делают это сами
# Использование: export ANDROID_SERIAL=$(<ядро>/emu/lock.sh acquire "" "проверка входа") ... adb ...
# Замок: каталог $EMU_LOCK_DIR/<serial>.d (mkdir атомарен), внутри файл info.
# Владелец: $EMU_OWNER, иначе $CLAUDE_CODE_SESSION_ID, иначе "<проект>:<ppid>".
# Протухший замок (не продлевался EMU_TTL_MIN, по умолчанию 120 мин) можно забрать; об этом печатается строка в stderr.
# adb/emulator требуют запуска вне песочницы (dangerouslyDisableSandbox) — как и gradle.
set -u
LOCK_DIR="${EMU_LOCK_DIR:-$HOME/.claude/emulator-locks}"
TTL_MIN="${EMU_TTL_MIN:-120}"
OWNER="${EMU_OWNER:-${CLAUDE_CODE_SESSION_ID:-$(basename "$PWD"):$PPID}}"
mkdir -p "$LOCK_DIR"

devices() { adb devices 2>/dev/null | awk 'NR>1 && $2=="device"{print $1}'; }
info() { cat "$LOCK_DIR/$1.d/info" 2>/dev/null; }
field() { info "$1" | sed -n "s/^$2=//p"; }
age_min() { local t; t=$(field "$1" ts); [ -n "$t" ] && echo $(( ($(date +%s) - t) / 60 )) || echo 99999; }
fresh() { [ -d "$LOCK_DIR/$1.d" ] && [ "$(age_min "$1")" -lt "$TTL_MIN" ]; }

write_info() { # serial goal; через rename, чтобы читающий не увидел пустой файл
  printf 'owner=%s\nts=%s\ngoal=%s\n' "$OWNER" "$(date +%s)" "$2" > "$LOCK_DIR/$1.d/info.$$" &&
    mv -f "$LOCK_DIR/$1.d/info.$$" "$LOCK_DIR/$1.d/info"
}
take() { # serial goal
  mkdir "$LOCK_DIR/$1.d" 2>/dev/null || return 1
  write_info "$1" "$2"
}
mine() { [ "$(field "$1" owner)" = "$OWNER" ]; }
# Захват, забирание протухшего и продление - по одному: иначе двое, увидевшие протухший замок, удаляют
# свежий замок друг друга. Мьютекс старше минуты остался от убитого процесса.
MUTEX="$LOCK_DIR/.mutex"
guard() {
  local i=0
  until mkdir "$MUTEX" 2>/dev/null; do
    [ -n "$(find "$MUTEX" -maxdepth 0 -mmin +1 2>/dev/null)" ] && rmdir "$MUTEX" 2>/dev/null
    i=$((i + 1)); [ "$i" -gt 100 ] && { echo "замки: не дождался $MUTEX" >&2; exit 3; }
    sleep 0.1
  done
  trap 'rmdir "$MUTEX" 2>/dev/null' EXIT
}

cmd="${1:-status}"; shift || true
case "$cmd" in
  status)
    printf '%-16s %-8s %-26s %-9s %s\n' DEVICE STATE OWNER AGE GOAL
    for s in $(devices); do
      if [ -d "$LOCK_DIR/$s.d" ]; then
        st=busy; fresh "$s" || st=stale
        printf '%-16s %-8s %-26s %-9s %s\n' "$s" "$st" "$(field "$s" owner)" "$(age_min "$s")m" "$(field "$s" goal)"
      else
        printf '%-16s %-8s\n' "$s" free
      fi
    done ;;
  acquire)
    want="${1:-}"; goal="${2:-}"
    list="${want:-$(devices)}"
    [ -z "$list" ] && { echo "нет запущенных эмуляторов (adb devices пуст)" >&2; exit 2; }
    guard
    for s in $list; do
      if [ -d "$LOCK_DIR/$s.d" ]; then
        if mine "$s"; then write_info "$s" "$(field "$s" goal)"; echo "$s"; exit 0; fi   # уже мой
        if ! fresh "$s"; then
          echo "замок $s протух ($(age_min "$s") мин, владелец $(field "$s" owner)) — забираю" >&2
          rm -rf "$LOCK_DIR/$s.d"
        else continue; fi
      fi
      if take "$s" "$goal"; then echo "$s"; exit 0; fi
    done
    echo "все эмуляторы заняты:" >&2; "$0" status >&2; exit 1 ;;
  touch)
    guard
    if [ -n "${1:-}" ]; then
      mine "$1" || { echo "замок $1 не мой ($(field "$1" owner)) — не продлеваю" >&2; exit 1; }
      write_info "$1" "$(field "$1" goal)"
    else
      for d in "$LOCK_DIR"/*.d; do
        [ -d "$d" ] || continue; s=$(basename "$d" .d)
        mine "$s" && write_info "$s" "$(field "$s" goal)"
      done
    fi
    exit 0 ;;
  release)
    if [ -n "${1:-}" ]; then
      [ "$(field "$1" owner)" = "$OWNER" ] || { echo "замок $1 не мой ($(field "$1" owner)) — не снимаю" >&2; exit 1; }
      rm -rf "$LOCK_DIR/$1.d"
    else
      for d in "$LOCK_DIR"/*.d; do
        [ -d "$d" ] || continue; s=$(basename "$d" .d)
        [ "$(field "$s" owner)" = "$OWNER" ] && rm -rf "$d" && echo "снят $s"
      done
      exit 0  # чужой замок последним в списке - не ошибка
    fi ;;
  *) sed -n '2,10p' "$0"; exit 64 ;;
esac
