# tapverdict

[English version](README.md)

Проверка Android-приложения на эмуляторе локальной моделью. Модель (ollama) выполняет пункты файла
задания, а итог выносят правила по логу приложения, дереву UI и снимкам, не модель.

## Требования

macOS (OCR через Vision), Android SDK в `~/Library/Android/sdk`, ollama,
`/usr/bin/python3` с PIL, для ввода не-ASCII - клавиатура ADBKeyBoard.

Один раз собрать OCR:

```
swiftc -O emu/vision_ocr.swift -o emu/vision_ocr
```

Сборка, запуск и чтение лога пока рассчитаны только на Flutter-приложения (Flutter через fvm). Замок эмулятора,
действия в UI и сверщик от фреймворка приложения не зависят.

## Тесты

Эмулятор, модель и приложение не нужны:

```
python3 tests/verify_table.py    # таблицы правил сверщика на синтетических данных
tests/lock_test.sh               # замок эмулятора, adb подменён заглушкой
```

## Использование

Единственная точка входа - `check`, команды перечислены в его шапке. Приложение описывается каталогом адаптера,
путь к нему - в `CHECK_APP_DIR`.

```
export CHECK_APP_DIR=/path/to/adapter
./check up --goal "список элементов"
./check agent --task "$CHECK_APP_DIR/tasks/items.md" --build
./check down
```

## Адаптер

- `config.py` - объект `CONFIG` класса `tapverdict.config.AppConfig`:

```python
from tapverdict.config import AppConfig

CONFIG = AppConfig(
    package="com.example.demo", repo="/path/to/demo",
    runs_dir="/path/to/data/runs", stats_file="/path/to/data/stats.jsonl",
    tasks_dir="/path/to/adapter/tasks", select_tsv="/path/to/adapter/tasks/select.tsv",
    default_task="/path/to/adapter/tasks/items.md", etalon="/path/to/adapter/etalon.json",
    avd="My_AVD", snapshot="demo_ready", ready_text="Элементы",
    tree_hash_cmd=["/path/to/demo/tree_hash.sh"],
)
```

- `plugins/__init__.py` - `register(api)`, описание в `tapverdict/plugins.py`.

## Файл задания

```
# Список элементов

## Общее
Заметки, которые модель видит с каждым пунктом.

## Подготовка
grant camera

## Пункт 1: возврат из подробностей
Открой первый элемент и нажми «Назад». Ожидание: список.
Сверка: возврат BACK → /
```

Строку `Сверка:` читает сверщик, модели она не показывается.

Команды без `ui` в строке пункта `Подготовка пункта:` - шаги подготовки (`network on|off`, `font_scale <x>`, шаги
адаптера); изменённое ими возвращается перед следующим пунктом и в конце прогона. Условия `Сверка:` по экрану и логу
(`якорь`, `на экране`, `внизу`, `нет на экране`, `порядок`, `в логе`, `нет в логе`, с необязательным `после «метка»`)
сверяются по состоянию, снятому после вердикта модели; формат - шапка `tapverdict/verify.py`.
`check agent --build --target <файл>` собирает с другой точкой входа.

## Что приложение пишет в лог

Шаблоны переопределяются в конфиге.

| Что | Формат | Нет в логе |
|---|---|---|
| хеш сборки | `Build commit: <hash>`, равен выводу `tree_hash_cmd` | прогон не начинается |
| переходы | `Nav[<tag>]: push\|pop <route> (prev: <route>)` | возвраты не засчитываются |
| запросы | `[http-request\|response\|error] … Status: <код>` | `check log errors\|hosts` пусты |

## Устройство

См. [docs/architecture.ru.md](docs/architecture.ru.md).

## Лицензия

См. [LICENSE](LICENSE).

## Участие

См. [CONTRIBUTING.md](CONTRIBUTING.md) (на английском).
