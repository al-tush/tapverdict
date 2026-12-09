# Architecture

[Русская версия](architecture.ru.md)

## Layers

| Layer | Where | What |
|---|---|---|
| core | this repository | emulator lock and session, UI actions, log slices, agent loop, rule verifier, audit, regression, statistics |
| adapter | your project, `CHECK_APP_DIR` | config, tasks, plugins, regression baseline |
| data | outside git | runs, screenshots, statistics |

The core does not import the adapter directly: it reads `config.py` and calls `plugins.register(api)`.

## A run

1. `emu/session.sh up` takes the lock, starts the emulator from a snapshot if needed and records the state of the
   app repository.
2. `tapverdict/agent.py` builds or installs the app and compares the logged build hash with the source tree.
3. `tapverdict/prep.py` brings the app to the starting state without a model. Before an item the harness may run
   its own preparation steps (network, font scale, adapter steps); what they change is restored before the next
   item and at the end of the run.
4. Each task item is a separate episode with a clean context. The model acts only through tools; every call is
   written to a step journal by the harness.
5. After the model's verdict the harness captures the screen, UI tree, bottom of the screen and episode log when the
   item's clauses need them. `tapverdict/verify.py` decides each item. An undecided item is repeated. An item whose
   preparation failed is not judged.
6. `tapverdict/audit.py` builds a package for a human to review afterwards. With `agent --video` the report and the
   package link to per-episode videos (`tapverdict/video.py`).
7. `emu/session.sh down` stops processes, releases the lock and reports files changed in the app repository.

## Text input

The model can only type the item's entries (`Ввод: «value» → «field»`) through the `fill` tool, so value and field are never
invented. `tapverdict/ui.py fill` finds the `EditText`, taps, clears, types in one `adb shell` call and reads the value from
the dump, so input is verified, not blind. The result is a `fill` step (`by`: model or harness) read by the
`введено «…» в «…»` clause. A value "from the operator" (SMS code) is requested through a file in `runs/<time>/operator/` and
typed only with `--operator`. A preflight before the episodes drops items that cannot start, without cold-start retries.
Entry format and rules: `README.ru.md`, "Ввод текста".

## Verdicts

The model's own verdict is only one input. An item is `принято` (accepted) when some attempt is confirmed by the
rules and none fails them; `дефект` (defect) after two rule failures and no confirmation; otherwise it is left
undecided or reported as behaviour not described by the task.

Questions about appearance go to two vision models; an answer counts only when they agree. Where a
deterministic signal exists, it replaces the models.

## Plugin points

Agent actions with their step checks, required actions of an item, conditions of the `Сверка:` line, signals used
instead of a model, preparation steps and their restore, parameters from the task header.

## Emulator lock

`emu/lock.sh` keeps voluntary locks in `~/.claude/emulator-locks` (override with `EMU_LOCK_DIR`), one directory per
device, so parallel sessions do not drive the same emulator. A lock not renewed for `EMU_TTL_MIN` (120) minutes can be taken over.
A repeated `acquire`, `touch` and every core script that works with the device renew it; bare `adb` calls do not.

## Regression

`tapverdict/regress.py` re-verifies accumulated runs and compares the outcomes with a baseline. Run it after every
change of the verifier. Runs and the baseline belong to the adapter.

## Limits

Russian only (output, task format, the Back button is found by its Russian label); macOS; one emulator at a time;
release builds write no log, so only the screen can be checked.
