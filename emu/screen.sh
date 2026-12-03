#!/usr/bin/env bash
# Состояние экрана текстом, чтобы не читать скриншот ради «где мы».
#   screen.sh [метка] [--dump] [--ocr] [--shot] [--cam] [--max N]
# Всегда: верхнее окно, фокус, новые события приложения с прошлого вызова (переходы, запросы с
# кодом не 2xx, исключения; метка «screen» ставится автоматически).
#   --dump  компактный UI-дамп (ui.py dump), до --max строк (по умолчанию 40)
#   --ocr   снимок + OCR Vision: строки текста сверху вниз (дамп Flutter часто без текста)
#   --shot  только сохранить снимок $ART/shots/NNN_<метка>.png и напечатать путь
#   --cam   разрешение камеры и её открытые клиенты
# Картинку ИИ открывает сам, только если для вердикта нужен вид экрана.
set -uo pipefail
CHECK_NAME=screen_state
source "$(dirname "$0")/lib.sh"
need_serial

label=state; dump=0; ocr=0; shot=0; cam=0; max=40
while [ $# -gt 0 ]; do
    case $1 in
        --dump) dump=1 ;; --ocr) ocr=1; shot=1 ;; --shot) shot=1 ;; --cam) cam=1 ;;
        --max) max=$2; shift ;;
        -*) die "неизвестный аргумент $1" ;;
        *) label=$1 ;;
    esac
    shift
done

focus=$(sh1 dumpsys window | sed -n 's/.*mCurrentFocus=Window{[^ ]* [^ ]* \([^}]*\)}.*/\1/p' | head -1)
echo "top=$(top_activity) focus=${focus:-?} pid=$(app_pid)"

if [ -f "$ART/marks/screen" ]; then
    ev=$(log_since screen | grep -E "$EVENTS_RE" | grep -vE "$CFG_EVENTS_NOISE_RE" | mask_query)
    n=$(grep -c . <<<"$ev")
    if [ "$n" -gt 0 ]; then
        echo "события с прошлого вызова: $n"
        sed -E 's/^.*(Nav\[|\[http-|Exception|\[error\]|E\/flutter)/\1/' <<<"$ev" | cut -c1-160 | tail -n 15
    else
        echo "событий с прошлого вызова нет"
    fi
fi
log_mark screen

if [ $dump = 1 ]; then
    "$PYDIR/ui.py" dump > "$ART/last_dump.txt" 2>&1
    echo "дамп: $(wc -l < "$ART/last_dump.txt" | tr -d ' ') элементов"
    head -n "$max" "$ART/last_dump.txt"
fi

if [ $shot = 1 ]; then
    n=$(ls "$ART/shots" | wc -l | tr -d ' ')
    png=$(printf '%s/shots/%03d_%s.png' "$ART" "$n" "$label")
    adbs exec-out screencap -p > "$png"
    echo "снимок: $png"
    if [ $ocr = 1 ]; then
        ocrbin=$EMU_DIR/vision_ocr
        [ -x "$ocrbin" ] || die "нет $ocrbin (сборка - шапка vision_ocr.swift)"
        "$ocrbin" "$png" | python3 -c '
import json, sys
d = json.loads(sys.stdin.read())
lines = sorted(d["lines"], key=lambda l: (l["y"] // 25, l["x"]))
rows, cur, y0 = [], [], None
for l in lines:
    if y0 is not None and l["y"] - y0 > 25:
        rows.append(cur); cur = []
    if not cur: y0 = l["y"]
    cur.append(l["text"])
if cur: rows.append(cur)
mx = int(sys.argv[1])
print(f"OCR: {len(rows)} строк")
for r in rows[:mx]: print("  " + " | ".join(r))
' "$max"
    fi
fi

if [ $cam = 1 ]; then
    perm=$(sh1 dumpsys package "$PKG" | grep -m1 'android.permission.CAMERA: granted' | sed -E 's/^ *//')
    mc=$(sh1 dumpsys media.camera)
    active=$(awk '/^Active Camera Clients:/{getline; print; exit}' <<<"$mc")
    [ "$active" = "[]" ] && open=нет || open="да: $(cut -c1-120 <<<"$active")"
    last=$(grep -E ': (CONNECT|DISCONNECT) ' <<<"$mc" | head -2 | sed -E 's/^ *//; s/ client for package/ /' | cut -c1-90 | LC_ALL=C tr '\n' ';')
    echo "камера: ${perm:-разрешения нет}; открыта сейчас: $open; последние события: $last"
fi
