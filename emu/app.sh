#!/usr/bin/env bash
# Сборка, установка и запуск приложения на устройстве под замком (session.sh up). Вывод - итог одной строкой.
#   app.sh run [--flavor f] [--env e] [--release] [-t tool/x_main.dart] [--timeout 600]
#       flutter run в фоне (лог $ART/run.log), ждать готовности. Готово - приложение наверху,
#       печатается pid, стенд по хостам запросов, VM Service. Сбой - причина и 5 строк лога.
#       Наборы flavor и env - config.flavors, config.envs.
#       run и build передают BUILD_COMMIT_HASH = хеш дерева приложения (config.tree_hash_cmd), он же в $ART/build_hash.
#   app.sh reload | restart     hot reload / hot restart, ждать Reloaded/Restarted в run.log
#       только для людей: define не меняется, строка "Build commit:" перестаёт соответствовать коду
#   app.sh stop                 остановить flutter run этой сессии
#   app.sh build [--flavor f] [--env dev|prod] [--release] [--checks] [-t tool/x_main.dart]
#       flutter build apk; --checks: разрешение и файлы из конфига в APK, выравнивание 16 КБ, размер
#   app.sh install <apk> [--uninstall]
#       adb install -r, проверить, что пакет действительно стоит. Несовместимая подпись - стоп с
#       подсказкой; удаление (стирает данные приложения) - только с --uninstall, по согласию пользователя
#   app.sh start [--timeout 60]  запустить приложение и дождаться, что оно наверху
set -uo pipefail
CHECK_NAME=app_run
source "$(dirname "$0")/lib.sh"

cmd=${1:-}; shift || true
flavor=$CFG_DEFAULT_FLAVOR; env=$CFG_DEFAULT_ENV; mode=debug; target=""; timeout=600; checks=0; uninstall=0; apk=""
while [ $# -gt 0 ]; do
    case $1 in
        --flavor) flavor=$2; shift ;;
        --env) env=$2; shift ;;
        --release) mode=release ;;
        -t) target=$2; shift ;;
        --timeout) timeout=$2; shift ;;
        --checks) checks=1 ;;
        --uninstall) uninstall=1 ;;
        -*) die "неизвестный аргумент $1" ;;
        *) apk=$1 ;;
    esac
    shift
done
build_args=$(python3 "$PYDIR/config.py" --build-args "$flavor" "$env") || die "нет такого flavor/env: $flavor/$env"
defines=()
while IFS= read -r x; do [ -n "$x" ] && defines+=("$x"); done <<< "$build_args"
defines+=("--$mode")   # flutter build apk без флага собирает release, а ждём apk режима $mode
if [ "$cmd" = run ] || [ "$cmd" = build ]; then
    # хеш рабочего дерева приложения -> строка лога сборки; обвязка агента сверяет её с деревом
    tree_cmd=()
    while IFS= read -r x; do tree_cmd+=("$x"); done < <(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from tapverdict import config; print("\n".join(config.load().tree_hash_cmd))' "$CORE_DIR")
    tree_hash=$("${tree_cmd[@]}") || die "команда хеша дерева не отработала"
    defines+=("--dart-define=$CFG_BUILD_HASH_DEFINE=$tree_hash")
    echo "$tree_hash" > "$ART/build_hash"
fi
FLUTTER=$(flutter_bin)
RUNPID=$ART/pids/flutter_run.pid

hosts() { strip_ansi < "$ART/run.log" | grep -oE 'http-request.*https?://[^/ ]+' | grep -oE 'https?://[^/ ]+' | sort | uniq -c | sort -rn | awk '{printf "%s%s×%s", (NR>1?", ":""), $2, $1}'; }

wait_top() { # таймаут; 0 - приложение наверху
    local t0=$SECONDS top
    while [ $((SECONDS - t0)) -lt "$1" ]; do
        top=$(top_activity)
        case $top in "$PKG"/*) return 0 ;; esac
        sleep 1
    done
    echo "наверху не приложение: ${top:-?}" >&2
    return 1
}

stop_run() {
    pid_alive "$RUNPID" || { rm -f "$RUNPID"; return 0; }
    local pid; pid=$(cat "$RUNPID")
    kill "$pid" 2>/dev/null
    for _ in $(seq 1 15); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    kill -9 "$pid" 2>/dev/null
    rm -f "$RUNPID"
}

case $cmd in
run)
    need_serial
    stop_run
    : > "$ART/run.log"
    ( cd "$REPO" && exec nohup "$FLUTTER" run -d "$SERIAL" "${defines[@]}" ${target:+-t "$target"} ) > "$ART/run.log" 2>&1 < /dev/null &
    echo $! > "$RUNPID"
    t0=$SECONDS; state=""
    while [ $((SECONDS - t0)) -lt "$timeout" ]; do
        sleep 2
        log=$(strip_ansi < "$ART/run.log")
        if grep -qE 'INSTALL_FAILED_ABORTED|User rejected' <<<"$log"; then state=rejected; break; fi
        if grep -q 'INSTALL_FAILED_UPDATE_INCOMPATIBLE' <<<"$log"; then state=incompatible; break; fi
        if grep -qE 'BUILD FAILED|Gradle task .* failed|Error launching application|Error: ' <<<"$log"; then state=failed; break; fi
        if grep -qE 'Dart VM Service|Flutter run key commands' <<<"$log"; then state=ready; break; fi
        pid_alive "$RUNPID" || { state=died; break; }
    done
    case $state in
    ready)
        if ! wait_top 20 2>/dev/null; then
            sh1 am start -n "$PKG/$CFG_ACTIVITY" >/dev/null   # APK встал, но приложение не вышло наверх
            wait_top 30 || { say "FAIL: сборка запущена, приложение не наверху (top=$(top_activity)); дальше: screen.sh --ocr"; exit 1; }
        fi
        for _ in $(seq 1 10); do grep -q 'http-request' "$ART/run.log" && break; sleep 1; done
        vm=$(strip_ansi < "$ART/run.log" | grep -oE 'http://127\.0\.0\.1:[0-9]+/[^ /]+=/' | head -1)
        say "ready за $((SECONDS - t0)) с: $flavor/$env/$mode app=$(app_version) pid=$(app_pid) хосты: $(hosts) ${vm:+vm=$vm} лог $ART/run.log"
        [ "$env" = "$CFG_WARN_ENV" ] && [ -n "$CFG_PROD_HOST_RE" ] && hosts | grep -qE "$CFG_PROD_HOST_RE" && echo "ВНИМАНИЕ: env=$env, а запросы идут на прод - стенд переключён внутри приложения?"
        exit 0 ;;
    rejected)
        stop_run
        say "FAIL: установку отклонили на устройстве (User rejected). flutter run при этом удаляет приложение - не повторять run: app.sh build, затем app.sh install <apk> и flutter attach"
        exit 1 ;;
    incompatible)
        stop_run
        say "FAIL: подпись установленного приложения другая (INSTALL_FAILED_UPDATE_INCOMPATIBLE). Нужен uninstall - стирает данные; только с согласия пользователя: app.sh install <apk> --uninstall"
        exit 3 ;;
    died|failed)
        stop_run
        say "FAIL ($state): $(strip_ansi < "$ART/run.log" | grep -m3 -E 'error|Error|FAILURE|failed' | tr '\n' ' '); полный лог $ART/run.log; после правки - app.sh run"
        strip_ansi < "$ART/run.log" | tail -5
        exit 1 ;;
    *)
        say "FAIL: таймаут $timeout с, flutter run оставлен работать; дальше: log.sh since или app.sh stop; лог $ART/run.log"
        strip_ansi < "$ART/run.log" | tail -5
        exit 1 ;;
    esac
    ;;
reload|restart)
    pid_alive "$RUNPID" || die "flutter run этой сессии не запущен: app.sh run"
    mark=$(wc -l < "$ART/run.log" | tr -d ' ')
    # только строки самого flutter tool (с начала строки), не лог приложения
    [ "$cmd" = reload ] && { sig=USR1; re='^Reloaded .* in '; } || { sig=USR2; re='^Restarted application in '; }
    kill -"$sig" "$(cat "$RUNPID")"
    for _ in $(seq 1 60); do
        line=$(tail -n +"$((mark + 1))" "$ART/run.log" | strip_ansi | grep -m1 -E "$re")
        [ -n "$line" ] && { say "$cmd: $line"; exit 0; }
        err=$(tail -n +"$((mark + 1))" "$ART/run.log" | strip_ansi | grep -m3 -E '^(Error|Hot reload was rejected|Try performing a hot restart|Lost connection)')
        [ -n "$err" ] && { say "FAIL $cmd: $err; дальше: app.sh restart или run"; exit 1; }
        sleep 1
    done
    echo "FAIL: нет Reloaded/Restarted за 60 с; хвост run.log:"; tail -n +"$((mark + 1))" "$ART/run.log" | strip_ansi | tail -5
    exit 1
    ;;
stop)
    stop_run; echo "flutter run остановлен"
    ;;
build)
    before=$(git -C "$REPO" status --porcelain)
    t_build=$(date +%s)
    ( cd "$REPO" && "$FLUTTER" build apk "${defines[@]}" ${target:+-t "$target"} ) > "$ART/build.log" 2>&1
    rc=$?
    [ "$(git -C "$REPO" status --porcelain)" = "$before" ] && tree=чистое || tree="ИЗМЕНИЛОСЬ сборкой (git status)"
    [ $rc = 0 ] || { say "FAIL build rc=$rc: $(strip_ansi < "$ART/build.log" | grep -m3 -E 'error|Error|FAILURE' | tr '\n' ' ')"; echo "лог $ART/build.log"; exit 1; }
    out="$REPO/${CFG_APK_PATH//\{flavor\}/$flavor}"; out=${out//\{mode\}/$mode}
    [ -f "$out" ] || die "сборка прошла, а APK нет: $out"
    [ "$(stat -f %m "$out")" -ge "$t_build" ] || die "APK старше этой сборки: $out (собран другой режим?)"
    msg="ok $out $(du -h "$out" | cut -f1), Build commit $tree_hash, дерево приложения $tree"
    if [ $checks = 1 ]; then
        bt=$(ls -d "$SDK"/build-tools/* | grep -v rc | sort -V | tail -1)
        cam=$("$bt/aapt2" dump permissions "$out" 2>/dev/null | grep -c "${CFG_APK_CHECK_PERMISSION:-^$}")
        "$bt/zipalign" -c -P 16 4 "$out" >/dev/null 2>&1 && al="16KB ok" || al="16KB FAIL"
        ml=$(unzip -l "$out" | grep -cE "${CFG_APK_CHECK_FILES_RE:-^$}")
        msg="$msg; ${CFG_APK_CHECK_PERMISSION##*.}=$cam, $al, файлов по шаблону=$ml"
    fi
    say "$msg"
    ;;
install)
    need_serial
    [ -f "$apk" ] || die "нет APK: $apk"
    out=$(adbs install -r -d "$apk" 2>&1)
    if grep -q INSTALL_FAILED_UPDATE_INCOMPATIBLE <<<"$out"; then
        if [ $uninstall = 1 ]; then
            adbs uninstall "$PKG" >/dev/null; out=$(adbs install "$apk" 2>&1)
        else
            say "FAIL: подпись другая. Удаление стирает данные приложения - только с согласия пользователя: повторить с --uninstall"
            exit 3
        fi
    fi
    grep -q Success <<<"$out" || { say "FAIL install: $(tail -2 <<<"$out" | tr '\n' ' ')"; exit 1; }
    if [ -z "$(sh1 pm path "$PKG")" ]; then   # бывает: Success, а пакета нет
        out=$(adbs install -r -d "$apk" 2>&1)
        [ -n "$(sh1 pm path "$PKG")" ] || { echo "FAIL: после двух установок пакета нет; $out"; exit 1; }
        echo "(понадобилась повторная установка)"
    fi
    say "installed $PKG $(app_version), $(sh1 dumpsys package "$PKG" | sed -n 's/^ *lastUpdateTime=//p' | head -1)"
    ;;
start)
    need_serial
    t0=$SECONDS
    sh1 am start -n "$PKG/$CFG_ACTIVITY" >/dev/null
    timeout=${timeout/600/60}
    wait_top "$timeout" && say "наверху за $((SECONDS - t0)) с, pid=$(app_pid)" || exit 1
    ;;
*)
    sed -n '2,21p' "$0"; exit 64 ;;
esac
