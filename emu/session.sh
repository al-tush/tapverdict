#!/usr/bin/env bash
# Сессия проверки на эмуляторе: замок, подъём, предполётная проверка, завершение.
#   session.sh up [--poster png] [--restart] [--goal "зачем"]
#       Эмулятор уже запущен - взять замок на него (только emulator-*, не USB-устройство).
#       Не запущен (или --restart) - ready.sh: AVD из снапшота (config.avd, config.snapshot),
#       затем замок. --restart убивает эмулятор
#       только под своим замком.
#   session.sh run <команда...>   команда с ANDROID_SERIAL, ADB, ART, UI_LOG и PATH к скриптам
#   session.sh status             устройство, замок, flutter run, верхнее окно
#   session.sh down [--kill] [--clean]
#       остановить запущенное скриптами (flutter run, наблюдатели), снять adb forward, выключить
#       режим полёта, вернуть конфиг постеров, сверить git приложения со стартом (изменившиеся пути), снять замок.
#   session.sh git-state          снимок изменённых путей приложения: «XY<tab>hash-object<tab>путь»
#   session.sh git-changes <снимок>
#       пути, изменившиеся после снимка: «сборка|параллельно<tab>было → стало<tab>путь». «сборка» - отслеживаемый
#       файл, который может переписать flutter build (BUILD_WRITES); остальное прогон не пишет.
#       --kill - выключить эмулятор; --clean - удалить каталог артефактов $ART.
# Вывод - одна-две строки. Вне песочницы (adb).
set -uo pipefail

# Сверка git приложения. git-state и git-changes - до lib.sh: только чтение репозитория, без сессии и записи в run_stats.
# Конфиг нужен и до lib.sh (git-state, git-changes). BUILD_WRITES - отслеживаемые файлы, которые может
# переписать сборка (pub get, gen-l10n, миграторы Flutter/Gradle).
cfg_sh=$(python3 "$(dirname "$0")/../tapverdict/config.py" --sh) || exit 2
eval "$cfg_sh"
BUILD_WRITES=$CFG_BUILD_WRITES_RE

git_state() {   # хеш содержимого - чтобы видеть повторную правку уже изменённого файла
    local mp=$CFG_REPO e st p h
    git -C "$mp" --no-optional-locks status --porcelain -uall -z | while IFS= read -r -d '' e; do
        st=${e:0:2}; p=${e:3}
        case $st in *R*|*C*) IFS= read -r -d '' _ ;; esac   # следом идёт старый путь
        h=-; [ -f "$mp/$p" ] && h=$(git -C "$mp" hash-object -- "$p")
        printf '%s\t%s\t%s\n' "$st" "$h" "$p"
    done
}

git_changes() {   # $1 - снимок git_state «до»
    local now
    now=$(git_state) || return 1
    BUILD_WRITES="$BUILD_WRITES" awk -F'\t' '
        $0 == "" { next }
        FILENAME == ARGV[1] { was[$3] = $1; wh[$3] = $2; next }
        { is[$3] = $1; ih[$3] = $2 }
        function out(p, a, b) {
            printf "%s\t[%s] → [%s]\t%s\n", (p ~ ENVIRON["BUILD_WRITES"] ? "сборка" : "параллельно"), a, b, p
        }
        END {
            for (p in is) if (!(p in was)) out(p, "не было", is[p]); else if (was[p] != is[p] || wh[p] != ih[p]) out(p, was[p], is[p])
            for (p in was) if (!(p in is)) out(p, was[p], "нет в status")
        }' "$1" <(printf '%s\n' "$now") | LC_ALL=C sort -t$'\t' -k1,1r -k3
}

case "${1:-}" in
git-state) git_state; exit ;;
git-changes) [ -f "${2:-}" ] || { echo "нет файла снимка: ${2:-}" >&2; exit 64; }; git_changes "$2"; exit ;;
esac

CHECK_NAME=emu_session
source "$(dirname "$0")/lib.sh"

cmd=${1:-status}; shift || true

emulators() { "$ADB" devices 2>/dev/null | awk 'NR>1 && $2=="device" && $1 ~ /^emulator-/ {print $1}'; }

preflight() {
    local api size dens font ver top dns ime stand
    api=$(sh1 getprop ro.build.version.sdk)
    size=$(sh1 wm size | awk '{print $NF}' | tail -1)
    dens=$(sh1 wm density | awk '{print $NF}' | tail -1)
    font=$(sh1 settings get system font_scale)
    ver=$(app_version); top=$(top_activity)
    # ICMP из эмулятора не проходит, поэтому смотрим только, разрешилось ли имя
    # вывод - в переменную: grep -q в конвейере под pipefail даёт SIGPIPE ping-у и ложный FAIL
    local png_out; png_out=$(sh1 ping -c1 -W3 "$CFG_DNS_PROBE_HOST" 2>&1)
    grep -q '^PING .*(' <<<"$png_out" && dns=ok || dns="FAIL (скилл dns-forwarder-android)"
    ime=$(sh1 settings get secure default_input_method)
    case "$ime" in *adbkeyboard*) ime=adbkeyboard ;; *) ime="${ime##*/} (кириллица не вводится)" ;; esac
    say "serial=$SERIAL api=$api $size/$dens font=$font app=${ver:-нет} top=${top:-?} dns=$dns ime=$ime"
    [ -z "$ver" ] && echo "дальше: приложения нет - app.sh run (или build + install)"
    [ -n "$ver" ] && [[ $top != "$PKG"/* ]] && echo "дальше: приложение не наверху - app.sh start"
    [ "$font" = "1.0" ] || echo "ВНИМАНИЕ: font_scale=$font, вёрстку проверяем при 1.0"
}

case "$cmd" in
up)
    rm -f "$ART/poster"   # кеш «какая картинка в камере» - не переживает чужой сессии и снапшота
    poster=""; restart=0; goal="проверка приложения (session)"; agent=${EMU_AGENT:-}
    while [ $# -gt 0 ]; do
        case $1 in
            --poster) poster=$2; shift ;;
            --restart) restart=1 ;;
            --goal) goal=$2; shift ;;
            --agent) agent=$2; shift ;;
            *) die "неизвестный аргумент $1" ;;
        esac
        shift
    done
    running=$(emulators | tr '\n' ' ')
    if [ -n "$running" ] && [ $restart = 0 ]; then
        SERIAL=$("$EMU_SH" acquire "$running" "$goal") || exit 1
    else
        if [ -n "$running" ]; then
            SERIAL=$("$EMU_SH" acquire emulator-5554 "$goal") || die "emulator-5554 занят - перезапуск невозможен"
        fi
        "$EMU_DIR/ready.sh" ${poster:+"$poster"} || die "ready.sh не поднял эмулятор (лог: \$TMPDIR/emu_ready.log)"
        SERIAL=$("$EMU_SH" acquire emulator-5554 "$goal") || exit 1
    fi
    echo "$SERIAL" > "$ART/serial"
    echo "$goal" > "$ART/goal"
    if [ -n "$agent" ]; then echo "$agent" > "$ART/agent"; else rm -f "$ART/agent"; echo "ВНИМАНИЕ: не указан --agent (claude или имя модели) - в базе успешности вызовы будут agent=unset"; fi
    export ANDROID_SERIAL=$SERIAL
    git_state > "$ART/git_before.txt"
    date +%s > "$ART/t_start"
    preflight
    echo "ART=$ART (журнал: tail $ART/journal.txt)"
    ;;
run)
    need_serial
    export ADB ART PKG PATH="$PYDIR:$EMU_DIR:$SDK/platform-tools:$PATH"
    "$@"  # не exec: иначе не сработает ловушка run_stats из lib.sh
    ;;
status)
    SERIAL=${ANDROID_SERIAL:-$(cat "$ART/serial" 2>/dev/null)}
    [ -n "$SERIAL" ] || { echo "сессии нет (ART=$ART)"; "$EMU_SH" status; exit 0; }
    run=$(pid_alive "$ART/pids/flutter_run.pid" && echo "жив pid $(cat "$ART/pids/flutter_run.pid")" || echo нет)
    echo "serial=$SERIAL замок=$(lock_owner "$SERIAL" | cut -c1-8) flutter_run=$run top=$(top_activity) ART=$ART"
    ;;
down)
    kill_emu=0; clean=0
    for a in "$@"; do case $a in --kill) kill_emu=1 ;; --clean) clean=1 ;; *) die "неизвестный аргумент $a" ;; esac; done
    need_serial
    procs=0
    rm -f "$ART/agent"  # следующий up без --agent не должен наследовать прежнего
    for p in "$ART"/pids/*.pid; do
        [ -f "$p" ] || continue
        pid=$(cat "$p")
        if kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null
            for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
            kill -9 "$pid" 2>/dev/null
            procs=$((procs + 1))
        fi
        rm -f "$p"
    done
    rm -f "$ART/poster"
    fwd=$(adbs forward --list 2>/dev/null | grep -c "^$SERIAL")
    adbs forward --remove-all 2>/dev/null
    sh1 cmd connectivity airplane-mode disable >/dev/null
    air=$(sh1 settings get global airplane_mode_on)
    font=$(sh1 settings get system font_scale)
    posters=$SDK/emulator/resources/Toren1BD.posters
    if [ -f "$posters.orig" ] && ! cmp -s "$posters" "$posters.orig"; then
        "$EMU_DIR/ready.sh" --restore-posters >/dev/null && pst="восстановлены" || pst="НЕ восстановлены"
    else
        pst="без изменений"
    fi
    changes=""
    if [ -f "$ART/git_before.txt" ] && changes=$(git_changes "$ART/git_before.txt"); then
        if [ -z "$changes" ]; then gst="как на старте"
        else gst="изменилось путей с начала сессии: $(grep -c . <<<"$changes") (из них файлов сборки $(grep -c '^сборка' <<<"$changes"))"
        fi
    else
        gst="?"
    fi
    [ $kill_emu = 1 ] && adbs emu kill >/dev/null 2>&1
    "$EMU_SH" release "$SERIAL" >/dev/null && lock="снят" || lock="НЕ снят"
    rm -f "$ART/serial"
    say "down $SERIAL: процессов остановлено $procs, forward снято $fwd, airplane=$air, font=$font, постеры $pst, git приложения $gst, замок $lock$([ $kill_emu = 1 ] && echo ', эмулятор выключен')"
    [ -n "$changes" ] && echo "$changes"
    if [ $clean = 1 ]; then rm -rf "$ART" && echo "артефакты удалены"; fi   # не «&&»: при clean=0 код выхода down был 1
    ;;
*)
    sed -n '2,19p' "$0"; exit 64 ;;
esac
