#!/usr/bin/env python3
"""Конфиг приложения. Каталог адаптера - только из CHECK_APP_DIR; в нём config.py с объектом CONFIG.

  config.py --sh                      значения для shell: CFG_<ПОЛЕ>='…'
  config.py --build-args <flavor> <env>   аргументы flutter, по одному в строке (код 1 - нет такого)

APP_PKG и MP_REPO из окружения перекрывают package и repo.
"""
import importlib.util
import os
import shlex
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]


@dataclass
class AppConfig:
    # приложение
    package: str
    repo: str
    runs_dir: str
    stats_file: str
    tasks_dir: str
    select_tsv: str
    default_task: str
    etalon: str
    activity: str = ".MainActivity"
    # эмулятор
    avd: str = ""
    snapshot: str = ""
    ready_text: str = ""
    camera_blank: str = ""
    lock_script: str = ""   # пусто - emu/lock.sh ядра
    dns_probe_host: str = "example.com"
    # сборка: имя flavor -> аргументы flutter; имя стенда -> аргументы
    flavors: dict = field(default_factory=lambda: {"default": []})
    envs: dict = field(default_factory=lambda: {"default": []})
    default_flavor: str = "default"
    default_env: str = "default"
    prod_host_re: str = ""
    warn_env: str = ""
    apk_path: str = "build/app/outputs/flutter-apk/app-{flavor}-{mode}.apk"
    build_hash_define: str = "BUILD_COMMIT_HASH"
    tree_hash_cmd: list = field(default_factory=list)
    build_writes_re: str = (r"^((local_plugins/.*/)?pubspec\.lock|android/gradle\.properties|android/app/gradle\.lockfile|"
                            r"android/gradle/wrapper/gradle-wrapper\.properties|ios/Podfile\.lock|\.metadata)$")
    apk_check_permission: str = ""
    apk_check_files_re: str = ""
    # контракт строк лога
    build_hash_re: str = r"Build commit: ([0-9a-z.]+)"
    nav_re: str = r"Nav\[\w+\]: \w+ \S+ \(prev: [^)]*\)"
    nav_grep: str = r"Nav\["
    events_re: str = r"Nav\[|http-(request|response|error)|Exception|\[error\]|E/flutter"
    events_noise_re: str = r"http-request|Status: 2[0-9][0-9]"
    log_example: str = "Exception"
    log_wrapper_re: str = ""   # префикс строки лога в выводе действий, которого нет в самом логе
    # подготовка
    home_text: str = ""
    overlays: dict = field(default_factory=dict)
    app_data_hook: str = ""
    # агент
    model: str = "qwen3-vl:30b-a3b-instruct"
    eye2: str = "qwen2.5vl:7b"
    branch_task_re: str = r"[A-Z]+-\d+"
    stats_no_sub: list = field(default_factory=list)
    vlm_dir: str = ""


def app_dir():
    d = os.environ.get("CHECK_APP_DIR")
    if not d:
        sys.exit("CHECK_APP_DIR не задан: каталог адаптера приложения (в нём config.py)")
    return Path(d).resolve()


_cfg = None


def load():
    global _cfg
    if _cfg is None:
        if str(CORE) not in sys.path:
            sys.path.insert(0, str(CORE))
        spec = importlib.util.spec_from_file_location("app_config", app_dir() / "config.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _cfg = mod.CONFIG
        _cfg.package = os.environ.get("APP_PKG") or _cfg.package
        _cfg.repo = os.environ.get("MP_REPO") or _cfg.repo
    return _cfg


def main():
    cfg = load()
    if sys.argv[1:2] == ["--sh"]:
        for k, v in asdict(cfg).items():
            if isinstance(v, str):
                print(f"CFG_{k.upper()}={shlex.quote(v)}")
    elif sys.argv[1:2] == ["--build-args"]:
        flavor = sys.argv[2] or cfg.default_flavor
        env = sys.argv[3] or cfg.default_env
        if flavor not in cfg.flavors or env not in cfg.envs:
            sys.exit(f"flavor: {'|'.join(cfg.flavors)}; env: {'|'.join(cfg.envs)}")
        for a in cfg.flavors[flavor] + cfg.envs[env]:
            print(a)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    sys.path.insert(0, str(CORE))
    main()
