#!/usr/bin/env bash
# Выборки из лога приложения с метки, без ручных wc -l / sed -n / снятия ANSI.
# Источник: $ART/run.log, пока жив flutter run этой сессии, иначе logcat (тег flutter).
#   log.sh mark [имя]                          поставить метку (по умолчанию «m»)
#   log.sh since [имя] [--grep RE] [--all] [--max N]
#       новые строки с метки: по умолчанию только события (переходы, запросы, ошибки);
#       --all - все строки; query-параметры URL маскируются; --full - строки целиком (без обрезки до 200)
#   log.sh count P1,P2,... [--since имя]       сколько раз встретился каждый шаблон
#   log.sh hosts [--since имя]                 хосты запросов: какой стенд
#   log.sh errors [--since имя]                ответы не 2xx, http-error, исключения
# Без --since - весь доступный лог.
set -uo pipefail
CHECK_NAME=log_slice
source "$(dirname "$0")/lib.sh"
need_serial

cmd=${1:-}; shift || true
name=m; re=""; full=0; all=0; max=40; since=""; pats=""
while [ $# -gt 0 ]; do
    case $1 in
        --grep) re=$2; shift ;; --all) all=1 ;; --full) full=1 ;; --max) max=$2; shift ;;
        --since) since=$2; shift ;;
        -*) die "неизвестный аргумент $1" ;;
        *) if [ "$cmd" = count ] && [ -z "$pats" ]; then pats=$1; else name=$1; fi ;;
    esac
    shift
done

src() { if [ -n "$since" ]; then log_since "$since"; else log_since __none__; fi; }

case $cmd in
mark)
    log_mark "$name"; echo "метка $name: $(log_source), $(cat "$ART/marks/$name")" ;;
since)
    [ -f "$ART/marks/$name" ] || die "нет метки $name: log.sh mark $name"
    out=$(log_since "$name")
    total=$(grep -c . <<<"$out")
    if [ $all = 0 ]; then out=$(grep -E "${re:-$EVENTS_RE}" <<<"$out"); elif [ -n "$re" ]; then out=$(grep -E "$re" <<<"$out"); fi
    shown=$(grep -c . <<<"$out")
    echo "с метки $name: строк $total, отобрано $shown$([ "$shown" -gt "$max" ] && echo ", показаны последние $max")"
    if [ $full = 1 ]; then
        # побайтово: на кириллице и обрезанных logcat символах sed в UTF-8 обрывает выгрузку
        [ "$shown" -gt 0 ] && LC_ALL=C sed -E 's/\?[^ ]+/?<…>/g' <<<"$out" | tail -n "$max"
    else
        [ "$shown" -gt 0 ] && mask_query <<<"$out" | cut -c1-200 | tail -n "$max"
    fi
    ;;
count)
    [ -n "$pats" ] || die "шаблоны: count P1,P2"
    out=$(src)
    IFS=',' read -ra arr <<<"$pats"
    for p in "${arr[@]}"; do printf '%6d  %s\n' "$(grep -cE -- "$p" <<<"$out")" "$p"; done
    ;;
hosts)
    src | grep -E 'http-request' | grep -oE 'https?://[^/ ]+' | sort | uniq -c | sort -rn ;;
errors)
    src | grep -E 'http-error|Status: [3-5][0-9][0-9]|Exception|\[error\]|E/flutter' | mask_query | cut -c1-200 | tail -n "$max" ;;
*)
    sed -n '2,13p' "$0"; exit 64 ;;
esac
