#!/usr/bin/env bash
# Все тесты ядра. Эмулятор, модели и приложение не нужны.
cd "$(dirname "$0")/.." || exit 2
PY=${CHECK_PYTHON:-/usr/bin/python3}
export PYTHONDONTWRITEBYTECODE=1
unset CHECK_APP_DIR APP_PKG MP_REPO ANDROID_SERIAL
rc=0
"$PY" tests/verify_table.py || rc=1
# каждый файл отдельным процессом: конфиг и реестр плагинов кэшируются в модулях
for f in tests/test_*.py; do echo "== $f"; "$PY" "$f" || rc=1; done
for f in tests/*_test.sh tests/test_*.sh; do [ -e "$f" ] || continue; echo "== $f"; "$f" || rc=1; done
[ $rc = 0 ] && echo "ВСЕ ТЕСТЫ ПРОШЛИ" || echo "ЕСТЬ СБОИ"
exit $rc
