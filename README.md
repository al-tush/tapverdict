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
tests/run.sh                     # all tests; adb and models are stubbed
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

## Text input

The model types nothing itself: the task item lists input entries and the `fill` tool picks one of them.

```
Ввод: «aspirin» → «Search», поле №1
Ввод: «9991234567» → «Phone», ожидается «+7 (999) 123-45-67»
Ввод: «1234» → «Code», способ: клавиши
Ввод: от оператора «SMS code» → «Code»
```

Value and field come from the entry (`fill` takes only the entry text, like `look` takes only the item's questions). The
field is one `EditText` found by text, description or hint (zero or several matches are refused); an unlabeled Flutter
field needs `поле №N` (N-th `EditText`, top to bottom). The harness taps, clears (an empty field is not cleared), types,
dumps the tree and returns the actual field value; an empty field is retyped once. `ожидается` declares the displayed value
(mask, `maxLength`): a mismatch with a declared expectation fails by rules, otherwise it is "doubtful". Cyrillic needs the
ADBKeyBoard IME, ASCII falls back to `input text`; passwords and payment fields are never typed from task text.
`от оператора` asks a human for a one-time code (e.g. SMS): the harness prints `ЖДУ ОПЕРАТОРА`, writes
`runs/<time>/operator/<step>.request.json` and waits for `<step>.answer`; it needs both the entry and `agent --operator`.
Items that cannot start (non-ASCII value without ADBKeyBoard, unparsed entry, operator without the flag) are marked
"not run by the agent" before any episode. Verify clause: `введено «aspirin» в «Search»`. Details: `README.ru.md`.

## Budgets, evidence and retries

Time norms and retries are `Key: value` lines in `## Общее` (all items) or in an item (replaces the common line of the same
key); the model never sees them. Without them nothing changes.

```
Budget: request PUT /api/v2/cart <= 3s on exceed: capture, fail
Abort: 40s
Retries: 2
```

- `Budget: <metric> <= <time> [on exceed: capture|warn|fail|flow <name>, ...]`; metrics: `request <METHOD|*> <path>` (log
  request-to-response/error time), `settle` (a harness wait), `feedback` (tap to visible change; needs a video measurer, not
  implemented yet - reported as "not measured", never as pass). Default action list: `fail, capture`.
- `Abort` is the harness wait limit, not a norm: a wait that never reaches its state is an environment anomaly (`anomaly`),
  not an app defect. `Retries: N` replaces `--retries`; an item accepted only on a retry is reported as flaky.
  `## Flow <name>` sections hold `Capture:` and `Expect:` conditions that are checked only if the branch was taken.
- `prep.wait_until(cond, what, abort, key)` waits in adapter steps; when the budget is exceeded it immediately writes
  `runs/<time>/evidence/<step>_<key>/` (`shot.png`, `dump.json`, `log.txt`, `meta.json`; at most 5 sets per run).
- `Setup:` / `Check:` / `Input:` are synonyms of the Russian keys. Details: `README.ru.md`.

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
