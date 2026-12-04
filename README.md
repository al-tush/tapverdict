# tapverdict

[Русская версия](README.ru.md)

Checks an Android app on an emulator with a local model. The model (ollama) performs the items of a
task file; the outcome is decided by rules over the app log, the UI tree and screenshots, not by the model.

The code, its output and the task format are currently in Russian.

## Requirements

macOS (OCR uses the Vision framework), Android SDK in `~/Library/Android/sdk`, ollama,
`/usr/bin/python3` with PIL, and the ADBKeyBoard keyboard for non-ASCII input.

Build the OCR helper once:

```
swiftc -O emu/vision_ocr.swift -o emu/vision_ocr
```

Building, running and log reading currently support only Flutter apps (Flutter via fvm). The emulator lock, UI
actions and the verifier do not depend on the app framework.

## Tests

No emulator, model or application needed:

```
python3 tests/verify_table.py    # rule tables of the verifier, synthetic data
tests/lock_test.sh               # emulator lock, adb is stubbed
```

## Usage

The only entry point is `check`; commands are listed in its header. The application is described by an adapter
directory passed in `CHECK_APP_DIR`.

```
export CHECK_APP_DIR=/path/to/adapter
./check up --goal "item list"
./check agent --task "$CHECK_APP_DIR/tasks/items.md" --build
./check down
```

## Adapter

- `config.py` - a `CONFIG` object of class `tapverdict.config.AppConfig`:

```python
from tapverdict.config import AppConfig

CONFIG = AppConfig(
    package="com.example.demo", repo="/path/to/demo",
    runs_dir="/path/to/data/runs", stats_file="/path/to/data/stats.jsonl",
    tasks_dir="/path/to/adapter/tasks", select_tsv="/path/to/adapter/tasks/select.tsv",
    default_task="/path/to/adapter/tasks/items.md", etalon="/path/to/adapter/etalon.json",
    avd="My_AVD", snapshot="demo_ready", ready_text="Items",
    tree_hash_cmd=["/path/to/demo/tree_hash.sh"],
)
```

- `plugins/__init__.py` - `register(api)`, see `tapverdict/plugins.py`.

## Task file

```
# Item list

## Общее
Notes the model sees with every item.

## Подготовка
grant camera

## Пункт 1: return from details
Open the first item, then press Back. Expected: the list.
Сверка: возврат BACK → /
```

The `Сверка:` line is read by the verifier and hidden from the model.

Commands without `ui` in an item line `Подготовка пункта:` are preparation steps (`network on|off`,
`font_scale <x>`, adapter steps); whatever they change is restored before the next item and at the end.
Screen and log clauses of `Сверка:` (`якорь`, `на экране`, `внизу`, `нет на экране`, `порядок`, `в логе`,
`нет в логе`, optionally `после «marker»`) are checked on a state captured after the model's verdict; see the header of `tapverdict/verify.py`.
`check agent --build --target <file>` builds with another entry point.

## What the app must log

Patterns can be overridden in the config.

| What | Format | If absent |
|---|---|---|
| build hash | `Build commit: <hash>`, equal to the output of `tree_hash_cmd` | the run does not start |
| navigation | `Nav[<tag>]: push\|pop <route> (prev: <route>)` | returns are not counted |
| requests | `[http-request\|response\|error] … Status: <code>` | `check log errors\|hosts` are empty |

## Layout and design

See [docs/architecture.md](docs/architecture.md).

## License

[PolyForm Noncommercial 1.0.0](LICENSE) plus an additional permission: a company where at least one person listed in
[CONTRIBUTORS.md](CONTRIBUTORS.md) works may use and modify the software for free, including commercially. See [LICENSE](LICENSE).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).
