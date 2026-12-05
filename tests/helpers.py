"""Общее для тестов ядра: временный адаптер и строки лога по контракту приложения. Без эмулятора и моделей."""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "tapverdict"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def tmpdir():
    d = Path(tempfile.mkdtemp(prefix="tv-test-"))
    atexit.register(shutil.rmtree, d, True)
    return d


def make_adapter(plugins="", **config):
    """Каталог адаптера с config.py; выставляет CHECK_APP_DIR. plugins - текст plugins/__init__.py."""
    d = tmpdir()
    values = dict(package="com.example.demo", repo=str(d / "repo"), runs_dir=str(d / "runs"),
                  stats_file=str(d / "stats.jsonl"), tasks_dir=str(d / "tasks"),
                  select_tsv=str(d / "tasks" / "select.tsv"), default_task=str(d / "tasks" / "items.md"),
                  etalon=str(d / "etalon.json"))
    values.update(config)
    for sub in ("repo", "runs", "tasks"):
        (d / sub).mkdir()
    args = ", ".join(f"{k}={v!r}" for k, v in values.items())
    (d / "config.py").write_text(f"from tapverdict.config import AppConfig\nCONFIG = AppConfig({args})\n")
    if plugins:
        (d / "plugins").mkdir()
        (d / "plugins" / "__init__.py").write_text(plugins)
    os.environ["CHECK_APP_DIR"] = str(d)
    return d


# строки лога приложения: единственное место в тестах, где записан их формат
def nav_line(action, route, prev, tag="home"):
    return f"Nav[{tag}]: {action} {route} (prev: {prev})"


def build_line(tree_hash):
    return f"Build commit: {tree_hash}"


def http_line(phase, status=200, url="https://example.com/items"):
    return f"[http-{phase}] GET {url} Status: {status}"
