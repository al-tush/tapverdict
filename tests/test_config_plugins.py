#!/usr/bin/env python3
"""config.py (загрузка адаптера, --sh, --build-args, переопределения окружением) и plugins.py
(регистрация, загрузка). Адаптер - временный."""
import os
import shlex
import subprocess
import sys
import unittest
from unittest import mock

import helpers
from tapverdict import config, plugins

CONFIG_PY = str(helpers.ROOT / "tapverdict" / "config.py")


class Base(unittest.TestCase):
    def setUp(self):
        # окружение, кэш конфига и реестр восстанавливаются после каждого теста
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in ("CHECK_APP_DIR", "APP_PKG", "MP_REPO"):
            os.environ.pop(k, None)
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        mods = mock.patch.dict(sys.modules)
        mods.start()
        self.addCleanup(mods.stop)
        for p in (mock.patch.object(sys, "dont_write_bytecode", True), mock.patch.object(config, "_cfg", None),
                  mock.patch.object(plugins, "_loaded", False), mock.patch.object(plugins, "REG", plugins.Registry())):
            p.start()
            self.addCleanup(p.stop)

    def cli(self, *args):
        return subprocess.run([sys.executable, CONFIG_PY, *args], capture_output=True, text=True)


class LoadTest(Base):
    def test_values_and_defaults(self):
        d = helpers.make_adapter(avd="Demo_AVD")
        cfg = config.load()
        self.assertEqual(("com.example.demo", str(d / "repo"), "Demo_AVD", ".MainActivity"),
                         (cfg.package, cfg.repo, cfg.avd, cfg.activity))
        self.assertEqual(({"default": []}, "default"), (cfg.flavors, cfg.default_env))

    def test_env_overrides_package_and_repo(self):
        helpers.make_adapter()
        os.environ.update(APP_PKG="com.example.other", MP_REPO="/nowhere/repo")
        cfg = config.load()
        self.assertEqual(("com.example.other", "/nowhere/repo"), (cfg.package, cfg.repo))

    def test_empty_override_is_ignored(self):
        d = helpers.make_adapter()
        os.environ.update(APP_PKG="", MP_REPO="")
        cfg = config.load()
        self.assertEqual(("com.example.demo", str(d / "repo")), (cfg.package, cfg.repo))

    def test_loaded_once(self):
        helpers.make_adapter()
        first = config.load()
        helpers.make_adapter(package="com.example.second")
        self.assertIs(first, config.load())
        self.assertEqual("com.example.demo", config.load().package)

    def test_no_app_dir(self):
        with self.assertRaises(SystemExit) as e:
            config.load()
        self.assertIn("CHECK_APP_DIR", str(e.exception.code))

    def test_missing_config_file(self):
        os.environ["CHECK_APP_DIR"] = str(helpers.tmpdir())
        with self.assertRaises(FileNotFoundError):
            config.load()

    def test_relative_app_dir_resolved(self):
        d = helpers.make_adapter()
        os.environ["CHECK_APP_DIR"] = os.path.relpath(d)
        self.assertEqual(d.resolve(), config.app_dir())

    def test_dict_defaults_not_shared(self):
        a = config.AppConfig(*["x"] * 8)
        b = config.AppConfig(*["x"] * 8)
        a.flavors["extra"] = []
        self.assertNotIn("extra", b.flavors)


class ShellExportTest(Base):
    def test_sh_values_survive_bash_eval(self):
        tricky = "it's \"q\" $HOME `id` ; & |\nвторая строка"
        helpers.make_adapter(ready_text=tricky, home_text="")
        r = self.cli("--sh")
        self.assertEqual(0, r.returncode, r.stderr)
        got = subprocess.run(["/bin/bash", "-c", r.stdout + '\nprintf "%s\\0%s\\0%s" "$CFG_READY_TEXT" "$CFG_HOME_TEXT" "$CFG_PACKAGE"'],
                             capture_output=True, text=True, check=True).stdout.split("\0")
        self.assertEqual([tricky, "", "com.example.demo"], got)

    def test_sh_only_strings(self):
        helpers.make_adapter()
        out = self.cli("--sh").stdout
        names = {w.split("=", 1)[0] for w in shlex.split(out)}
        self.assertIn("CFG_NAV_RE", names)
        for absent in ("CFG_FLAVORS", "CFG_ENVS", "CFG_TREE_HASH_CMD", "CFG_OVERLAYS", "CFG_STATS_NO_SUB"):
            self.assertNotIn(absent, names)

    def test_sh_applies_env_override(self):
        helpers.make_adapter()
        os.environ["APP_PKG"] = "com.example.other"
        self.assertIn("CFG_PACKAGE=com.example.other\n", self.cli("--sh").stdout)

    def test_sh_without_app_dir_fails(self):
        r = self.cli("--sh")
        self.assertEqual((1, ""), (r.returncode, r.stdout))
        self.assertIn("CHECK_APP_DIR", r.stderr)


class BuildArgsTest(Base):
    def setUp(self):
        super().setUp()
        helpers.make_adapter(flavors={"free": ["--flavor", "free"], "paid": ["--flavor", "paid"]},
                             envs={"dev": ["--dart-define=ENV=dev"], "prod": ["--dart-define=NAME=a b"]},
                             default_flavor="free", default_env="dev")

    def test_flavor_then_env_one_per_line(self):
        r = self.cli("--build-args", "paid", "prod")
        self.assertEqual((0, ["--flavor", "paid", "--dart-define=NAME=a b"]), (r.returncode, r.stdout.splitlines()))

    def test_empty_means_default(self):
        r = self.cli("--build-args", "", "")
        self.assertEqual(["--flavor", "free", "--dart-define=ENV=dev"], r.stdout.splitlines())

    def test_unknown_flavor_or_env(self):
        for args in (("nope", "dev"), ("free", "nope")):
            r = self.cli("--build-args", *args)
            self.assertEqual((1, ""), (r.returncode, r.stdout), args)
            self.assertIn("free|paid", r.stderr)
            self.assertIn("dev|prod", r.stderr)

    def test_unknown_command_prints_usage(self):
        r = self.cli("--what")
        self.assertEqual(1, r.returncode)
        self.assertIn("--build-args", r.stderr)


class RegistryTest(Base):
    def test_registration(self):
        reg = plugins.Registry()
        f = lambda *a: None
        reg.action("probe", {"name": "probe"}, f, verify=f, after="look", acts=True)
        reg.action("read", {"name": "read"}, f)
        reg.required(f)
        reg.clause("re", f)
        reg.look_signal("sub", f)
        reg.restore(f)
        reg.prep("op", f, f)
        reg.prep("late", f, f, stage="after_overlays")
        a, b = reg.actions["probe"], reg.actions["read"]
        self.assertEqual(("probe", f, f, "look", True), (a.name, a.run, a.verify, a.after, a.acts))
        self.assertEqual((None, "screen", False), (b.verify, b.after, b.acts))
        self.assertEqual(([f], [("re", f)], [("sub", f)], [f]),
                         (reg.required_checks, reg.clauses, reg.look_signals, reg.restores))
        self.assertEqual(("after_launch", "after_overlays"), (reg.preps["op"].stage, reg.preps["late"].stage))
        self.assertEqual({}, reg.task_options("header"))
        self.assertTrue(reg.cache_keep("x"))
        self.assertIsNone(reg.regress_opts("run"))

    def test_registries_are_independent(self):
        a, b = plugins.Registry(), plugins.Registry()
        a.restore(len)
        a.action("x", {}, len)
        self.assertEqual(([], {}), (b.restores, b.actions))


class PluginLoadTest(Base):
    PLUGIN = ("from . import extra\n"
              "def register(api):\n"
              "    api.action('probe', {'name': 'probe'}, extra.run)\n"
              "    api.restore(extra.run)\n")

    def adapter(self):
        d = helpers.make_adapter(plugins=self.PLUGIN)
        (d / "plugins" / "extra.py").write_text("def run(*a):\n    return 0, 'ran'\n")

    def test_register_called_with_relative_import(self):
        self.adapter()
        reg = plugins.load()
        self.assertIs(plugins.REG, reg)
        self.assertEqual((0, "ran"), reg.actions["probe"].run(None, {}))

    def test_register_called_once(self):
        self.adapter()
        plugins.load()
        self.assertEqual(1, len(plugins.load().restores))

    def test_missing_plugins(self):
        helpers.make_adapter()
        with self.assertRaises(FileNotFoundError):
            plugins.load()

    def test_failed_load_is_not_remembered(self):
        d = helpers.make_adapter(plugins="def register(api):\n    raise RuntimeError('boom')\n")
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                plugins.load()
        self.assertTrue((d / "plugins").is_dir())


if __name__ == "__main__":
    unittest.main()
