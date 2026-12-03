#!/usr/bin/env bash
# Внутреннее состояние приложения (только debug-сборка: run-as). Копии файлов - в $ART/appdata/.
#   app_data.sh [--grep P1,P2,...]
# Печатает: версию и флаги сборки, разрешение камеры, ключи SharedPreferences (без значений); остальное -
# хук адаптера (config.app_data_hook, подключается через source: есть $D, $pats и функция pull).
set -uo pipefail
CHECK_NAME=app_data
source "$(dirname "$0")/lib.sh"
need_serial

pats=""
[ "${1:-}" = --grep ] && pats=${2:-}
D=$ART/appdata; mkdir -p "$D"

pkg=$(sh1 dumpsys package "$PKG")
ver=$(sed -n 's/^ *versionName=//p' <<<"$pkg" | head -1)
upd=$(sed -n 's/^ *lastUpdateTime=//p' <<<"$pkg" | head -1)
dbg=$(grep -m1 -o 'DEBUGGABLE' <<<"$pkg")
cam=$(grep -m1 -oE 'android.permission.CAMERA: granted=[a-z]+(, flags=\[[^]]*\])?' <<<"$pkg")
echo "версия $ver, обновлено $upd, ${dbg:-не debug (run-as недоступен)}; ${cam:-CAMERA не запрашивалось}"
[ -n "$dbg" ] || exit 0

pull() { adbs exec-out run-as "$PKG" cat "$1" > "$D/$(basename "$1")" 2>/dev/null && [ -s "$D/$(basename "$1")" ]; }

if pull shared_prefs/FlutterSharedPreferences.xml; then
    keys=$(grep -oE 'name="flutter\.[^"]+"' "$D/FlutterSharedPreferences.xml" | sed -E 's/name="flutter\.//; s/"$//')
    echo "prefs: $(grep -c . <<<"$keys") ключей: $(tr '\n' ' ' <<<"$keys" | cut -c1-400)"
fi

[ -n "$CFG_APP_DATA_HOOK" ] && source "$CFG_APP_DATA_HOOK"
echo "копии: $D"
