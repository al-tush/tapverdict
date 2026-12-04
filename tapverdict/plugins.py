"""Реестр плагинов адаптера. Адаптер - пакет CHECK_APP_DIR/plugins с функцией register(api).

  api.action(...)      инструмент агента и, если есть, сверка его шага
  api.required(fn)     fn(item, ep) -> [(статус, заметка)]: чего по тексту пункта не сделано
  api.clause(re, fn)   условие строки «Сверка:»: fn(ep, match, run, cache) -> (статус, текст)
  api.look_signal(substr, fn)   признак вместо глаз: fn(step, run) -> (yes|no|None, источник)
  api.prep(op, ...)    шаг подготовки (в «## Подготовка» и в строке пункта)
  api.restore(fn)      fn(h): вернуть состояние, изменённое шагами адаптера
  api.task_options     fn(шапка задания) -> dict параметров сверки
Статусы: ok | wrong | other | weak | partial.
"""
import importlib.util
import sys


class Action:
    def __init__(self, name, schema, run, verify=None, after="screen", acts=False):
        """schema - {name, description, parameters}; run(runner, args) -> (rc, вывод);
        verify(ep, idx, run, cache, opts) -> (статус, заметка, текст отметки); after - после какого
        инструмента показать модели; acts - действие на экране (а не только чтение)."""
        self.name, self.schema, self.run, self.verify = name, schema, run, verify
        self.after, self.acts = after, acts


class Prep:
    def __init__(self, parse, run, stage):
        """parse(args) -> args или None (не разобрано); stage: after_launch - run(h, args) на каждую строку,
        after_overlays - run(h, [args, ...]) один раз на все строки. h - модуль prep."""
        self.parse, self.run, self.stage = parse, run, stage


class Registry:
    def __init__(self):
        self.actions = {}
        self.required_checks = []
        self.clauses = []
        self.look_signals = []
        self.preps = {}
        self.restores = []
        self.ready_texts = []
        self.weak_marks = []
        self.pushes = []          # fn(step) -> маршрут, открытый действием, или None
        self.attempt_start = []   # fn(ep, cache)
        self.task_options = lambda header: {}
        self.cache_file = "cache.json"
        self.cache_keep = lambda value: True
        self.empty_note = "проверять нечего"
        self.regress_fix = {}     # (прогон, пункт) -> запись эталона
        self.regress_opts = lambda run: None

    def action(self, name, schema, run, **kw):
        self.actions[name] = Action(name, schema, run, **kw)

    def required(self, fn):
        self.required_checks.append(fn)

    def clause(self, regex, fn):
        self.clauses.append((regex, fn))

    def look_signal(self, substr, fn):
        self.look_signals.append((substr, fn))

    def restore(self, fn):
        self.restores.append(fn)

    def prep(self, op, parse, run, stage="after_launch"):
        self.preps[op] = Prep(parse, run, stage)


REG = Registry()
_loaded = False


def load():
    global _loaded
    if not _loaded:
        from tapverdict import config
        d = config.app_dir() / "plugins"
        spec = importlib.util.spec_from_file_location("app_plugins", d / "__init__.py", submodule_search_locations=[str(d)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules["app_plugins"] = mod
        spec.loader.exec_module(mod)
        mod.register(REG)
        _loaded = True
    return REG
