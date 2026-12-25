"""
Тесты Deploy Engine v4.6.0: права доступа (mode) для всех типов юнитов и работа с Python venv (общий + isolated).
"""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "files")))

from lib.config import load_config
from lib.core.engine import Engine
from lib.core.execution_context import ExecutionContext
from lib.env.env_reload_service import EnvReloadService


def _mode(path: str) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class TestV46ModeAndVenv(unittest.TestCase):
    """Проверяет исправленную обработку mode в manifest.json и двухуровневую систему venv."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="de_v46_mv_")
        self.repo_dir = os.path.join(self.tmp, "repo")
        self.sb_dir = os.path.join(self.tmp, "sandbox")
        self.presets_dir = os.path.join(self.tmp, "presets")
        os.makedirs(self.repo_dir, exist_ok=True)
        os.makedirs(self.presets_dir, exist_ok=True)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_engine(self) -> Engine:
        ctx = ExecutionContext(sandbox=True, sandbox_os="debian", sandbox_dir=self.sb_dir, non_interactive=True)
        eng = Engine(ctx)
        eng.env_manager.local_env_dir = self.presets_dir
        return eng

    def _create_pkg(self, name: str, manifest: dict, files: dict) -> str:
        pkg_dir = os.path.join(self.repo_dir, name)
        os.makedirs(pkg_dir, exist_ok=True)
        for rel, content in files.items():
            full = os.path.join(pkg_dir, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(content)
        with open(os.path.join(pkg_dir, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=2)
        return pkg_dir

    def test_env_unit_respects_explicit_modes_0644_0640_0600_and_preserves_on_reload(self):
        for pkg_name, mode_str, exp_file, exp_dir in [
            ("env-pub", "0644", 0o644, 0o755),
            ("env-grp", "0640", 0o640, 0o750),
            ("env-priv", None, 0o600, 0o700),
        ]:
            unit = {"type": "env", "src": "deploy.env"}
            if mode_str is not None:
                unit["mode"] = mode_str
            self._create_pkg(
                pkg_name,
                {"name": pkg_name, "version": "1.0.0", "units": {"deploy.env": unit}},
                {"deploy.env": "APP_PORT=8080\n"},
            )

        eng = self._make_engine()
        eng.discover_packages([self.repo_dir], force_rescan=True)
        eng.install_packages(["env-pub", "env-grp", "env-priv"])

        for pkg_name, exp_file, exp_dir in [
            ("env-pub", 0o644, 0o755),
            ("env-grp", 0o640, 0o750),
            ("env-priv", 0o600, 0o700),
        ]:
            env_dir = os.path.join(self.sb_dir, "etc", "default", f"de_{pkg_name}")
            env_file = os.path.join(env_dir, f"{pkg_name}.env")
            self.assertEqual(_mode(env_file), exp_file, f"{pkg_name} env file mode")
            self.assertEqual(_mode(env_dir), exp_dir, f"{pkg_name} env dir mode")

        # Применение пресета (config --apply) не должно сбрасывать 0644 обратно в 0600
        pub_env = os.path.join(self.sb_dir, "etc", "default", "de_env-pub", "env-pub.env")
        eng.env_manager.save_local_preset("env-pub", os.path.join(self.repo_dir, "env-pub", "deploy.env"), {"APP_PORT": "9090"})
        EnvReloadService(eng).apply_env_and_reload("env-pub", from_preset=True)
        self.assertEqual(_mode(pub_env), 0o644)

    def test_file_dir_script_and_data_respect_explicit_mode(self):
        self._create_pkg(
            "perm-app",
            {
                "name": "perm-app",
                "version": "1.0.0",
                "units": {
                    "secret.sh": {"type": "script", "src": "scripts/secret.sh", "mode": "0700"},
                    "files": {"type": "file", "src": "files", "mode": "0700"},
                    "state_dir": {"type": "data", "src": "data_tpl", "mode": "0600"},
                },
            },
            {
                "scripts/secret.sh": "#!/bin/sh\necho ok\n",
                "files/main.py": "#!/usr/bin/env python3\nprint('hi')\n",
                "files/secret.conf": "token=abc\n",
                "data_tpl/item.txt": "keepme\n",
            },
        )
        eng = self._make_engine()
        eng.discover_packages([self.repo_dir], force_rescan=True)
        eng.install_packages(["perm-app"])

        secret_sh = os.path.join(self.sb_dir, "usr", "local", "bin", "secret.sh")
        files_dir = os.path.join(self.sb_dir, "opt", "de_perm-app", "files")
        main_py = os.path.join(files_dir, "main.py")
        conf_f = os.path.join(files_dir, "secret.conf")
        data_sub = os.path.join(self.sb_dir, "var", "lib", "de_perm-app", "state_dir")

        self.assertEqual(_mode(secret_sh), 0o700)
        self.assertEqual(_mode(files_dir), 0o700)
        self.assertEqual(_mode(main_py), 0o700)
        self.assertEqual(_mode(conf_f), 0o600)
        # data-директория с mode 0600 должна получить +x для владельца (0700)
        self.assertEqual(_mode(data_sub), 0o700)

    def test_config_auto_venv_path_outside_files_dir(self):
        cfg = load_config(
            engine_root="/opt/de_deploy-engine/files",
            prod_config_path=Path(self.tmp) / "nonexistent.env",
            prod_data_dir=self.tmp,
            env_map={"DE_VENV_PATH": "#AUTO#"},
            platform_name="linux",
            is_root=True,
        )
        self.assertEqual(cfg["VENV_PATH"], "/opt/de_deploy-engine/venv")
        self.assertNotIn("/files/", cfg["VENV_PATH"])

    def test_venv_shared_and_isolated_macros_and_cleanup(self):
        self._create_pkg(
            "shared-py",
            {
                "name": "shared-py",
                "version": "1.0.0",
                "python_packages": ["rich"],
                "units": {"run.sh": {"type": "script", "src": "run.sh"}},
            },
            {"run.sh": "#!/bin/sh\necho {{PKG_VENV}} {{PKG_PYTHON}}\n"},
        )
        self._create_pkg(
            "iso-py",
            {
                "name": "iso-py",
                "version": "1.0.0",
                "venv": "isolated",
                "python_packages": ["textual"],
                "units": {"iso.sh": {"type": "script", "src": "iso.sh"}},
            },
            {"iso.sh": "#!/bin/sh\necho {{PKG_VENV}} {{PKG_PYTHON}}\n"},
        )

        eng = self._make_engine()
        eng.discover_packages([self.repo_dir], force_rescan=True)

        created_venvs = []

        def fake_ensure_venv(venv_dir, system_site_packages=False):
            os.makedirs(os.path.join(venv_dir, "bin"), exist_ok=True)
            py = os.path.join(venv_dir, "bin", "python3")
            with open(py, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(py, 0o755)
            created_venvs.append(venv_dir)
            return py

        with patch.object(eng.py_manager, "ensure_venv", side_effect=fake_ensure_venv):
            eng.install_packages(["shared-py", "iso-py"])

        shared_venv = os.path.join(self.sb_dir, "opt", "de_deploy-engine", "venv")
        iso_venv = os.path.join(self.sb_dir, "opt", "de_iso-py", "venv")
        self.assertIn(shared_venv, created_venvs)
        self.assertIn(iso_venv, created_venvs)

        with open(os.path.join(self.sb_dir, "usr", "local", "bin", "run.sh"), "r", encoding="utf-8") as fh:
            self.assertIn(shared_venv, fh.read())
        with open(os.path.join(self.sb_dir, "usr", "local", "bin", "iso.sh"), "r", encoding="utf-8") as fh:
            self.assertIn(iso_venv, fh.read())

        # Удаление iso-py удаляет его изолированный venv, но сохраняет общий venv
        eng.uninstall_package("iso-py")
        self.assertFalse(os.path.exists(iso_venv))
        self.assertTrue(os.path.isdir(shared_venv))

        # Удаление shared-py НЕ удаляет общий venv
        eng.uninstall_package("shared-py")
        self.assertTrue(os.path.isdir(shared_venv))


if __name__ == "__main__":
    unittest.main()
