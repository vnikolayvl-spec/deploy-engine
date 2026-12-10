"""
Модульные тесты v3.2.0 (часть 1):
- Статический аудит скриптов хуков на rm/find -delete/shutil.rmtree (HookScriptAuditor).
- Runtime PATH-обёртка rm (RmGuardRunner): логирование, блокировка защищённых путей и LIFO-откат.
- Интерактивный #GEN# / #GEN:pkg:...# в CLI, тихая автогенерация и сохранение значений при обновлении.
- Живое применение .env (config --apply, on_env_change, macOS .plist и diff после редактора).
"""
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

FILES_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "files"))
if FILES_DIR not in sys.path:
    sys.path.insert(0, FILES_DIR)

from lib.core.deploy_engine_error import DeployEngineError
from lib.core.engine import Engine
from lib.core.execution_context import ExecutionContext
from lib.env.env_config_editor import EnvConfigEditor
from lib.env.env_confirmation_gate import EnvConfirmationGate
from lib.env.env_reload_service import EnvReloadService
from lib.lifecycle.hook_script_auditor import HookScriptAuditor
from lib.lifecycle.rm_guard_runner import RmGuardRunner


class TestV32HooksAndEnv(unittest.TestCase):
    """Тесты защиты хуков от rm, интерактивного #GEN# и живого применения .env."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="de_v32_hooks_env_")
        self.repo_dir = os.path.join(self.tmp, "repo")
        self.sb_dir = os.path.join(self.tmp, "sandbox")
        self.presets_dir = os.path.join(self.tmp, "presets")
        for d in (self.repo_dir, self.sb_dir, self.presets_dir):
            os.makedirs(d, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_engine(self, sandbox_os="debian", non_interactive=False, sb_dir=None, log_list=None):
        ctx = ExecutionContext(
            sandbox=True,
            sandbox_os=sandbox_os,
            sandbox_dir=sb_dir or self.sb_dir,
            non_interactive=non_interactive,
            json_output=True,
        )
        if log_list is not None:
            ctx.add_log_listener(log_list.append)
        eng = Engine(context=ctx)
        eng.registry.cache_manager.cache_file_path = os.path.join(self.tmp, "packages_cache.json")
        eng.env_manager.local_env_dir = self.presets_dir
        return eng

    def _write_pkg(self, name, manifest, files=None):
        pkg_dir = os.path.join(self.repo_dir, name)
        os.makedirs(os.path.join(pkg_dir, "files"), exist_ok=True)
        with open(os.path.join(pkg_dir, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=2, ensure_ascii=False)
        for rel, content in (files or {}).items():
            full = os.path.join(pkg_dir, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(content)
            if rel.endswith(".sh"):
                os.chmod(full, 0o755)
        return pkg_dir

    def test_hook_script_auditor_nested_and_cli_modes(self):
        self._write_pkg(
            "clean-hook",
            {
                "name": "clean-hook",
                "version": "1.0.0",
                "platforms": ["linux", "macos"],
                "post_install": ["bash {{PKG_DIR}}/files/run.sh"],
                "units": {},
            },
            files={
                "files/run.sh": "#!/usr/bin/env bash\n# rm -rf / — комментарий игнорируется\nsource ./helper.sh\n",
                "files/helper.sh": "#!/usr/bin/env bash\nrm -rf /tmp/de_demo_cache\nfind /tmp/x -delete\n",
            },
        )
        eng = self._make_engine(non_interactive=False)
        eng.discover_packages(self.repo_dir)
        findings = HookScriptAuditor.audit_packages(eng, ["clean-hook"])
        self.assertEqual(len(findings), 2)
        self.assertTrue(any(f["kind"] == "rm" and f["rel_script"].endswith("helper.sh") for f in findings))
        self.assertTrue(any(f["kind"] == "find-delete" for f in findings))

        self.assertFalse(HookScriptAuditor.confirm_in_cli(eng, ["clean-hook"], input_fn=lambda _p: "n"))
        self.assertTrue(HookScriptAuditor.confirm_in_cli(eng, ["clean-hook"], input_fn=lambda _p: "y"))

        logs = []
        eng_ni = self._make_engine(non_interactive=True, log_list=logs)
        eng_ni.discover_packages(self.repo_dir)
        self.assertTrue(HookScriptAuditor.confirm_in_cli(eng_ni, ["clean-hook"]))
        self.assertTrue(any("PATH-обёртки rm" in m for m in logs))

    def test_rm_guard_allows_safe_blocks_protected_and_rolls_back(self):
        safe_dir = os.path.join(self.tmp, "work", "sub")
        os.makedirs(safe_dir, exist_ok=True)
        safe_file = os.path.join(safe_dir, "temp.txt")
        with open(safe_file, "w", encoding="utf-8") as fh:
            fh.write("ok")

        audit_lines = []
        with RmGuardRunner.guard_env(os.environ, "demo-pkg", log_fn=audit_lines.append) as env:
            res_ok = subprocess.run(["rm", "-f", safe_file], env=env, capture_output=True, text=True)
            self.assertEqual(res_ok.returncode, 0)
            self.assertFalse(os.path.exists(safe_file))

            res_bad = subprocess.run(["rm", "-rf", "/etc"], env=env, capture_output=True, text=True)
            self.assertEqual(res_bad.returncode, 126)
            self.assertIn("БЛОКИРОВКА", res_bad.stderr)

            link_etc = os.path.join(safe_dir, "escape_link")
            os.symlink("/etc", link_etc)
            res_sym = subprocess.run(["rm", "-rf", link_etc], env=env, capture_output=True, text=True)
            self.assertEqual(res_sym.returncode, 126)
            self.assertIn("realpath", res_sym.stderr)

        self.assertTrue(any("[rm-guard][demo-pkg] rm -f" in line for line in audit_lines))
        self.assertTrue(any("БЛОКИРОВКА" in line for line in audit_lines))

        # Опасный rm внутри скрипта post_install -> ошибка и атомарный LIFO-откат файла юнита
        self._write_pkg(
            "bad-hook-pkg",
            {
                "name": "bad-hook-pkg",
                "version": "1.0.0",
                "platforms": ["linux", "macos"],
                "post_install": ["bash {{PKG_DIR}}/files/bad.sh"],
                "units": {"bin_tool": {"src": "files/tool.sh", "dest": "/usr/local/bin/bad-tool", "mode": "0755"}},
            },
            files={"files/tool.sh": "#!/usr/bin/env bash\necho hi\n", "files/bad.sh": "#!/usr/bin/env bash\nrm -rf /etc\n"},
        )
        eng = self._make_engine(non_interactive=True)
        eng.discover_packages(self.repo_dir, force_rescan=True)
        with self.assertRaises(DeployEngineError):
            eng.install_packages(["bad-hook-pkg"])
        self.assertFalse(os.path.exists(os.path.join(self.sb_dir, "usr", "local", "bin", "bad-tool")))
        self.assertIsNone(eng.state_repo.get_installed_package("bad-hook-pkg"))

        # Прямой rm в manifest.json по-прежнему запрещён
        self._write_pkg(
            "direct-rm-pkg",
            {"name": "direct-rm-pkg", "version": "1.0.0", "platforms": ["linux", "macos"], "post_install": ["rm -f /tmp/nope"], "units": {}},
        )
        eng2 = self._make_engine(non_interactive=True)
        eng2.discover_packages(self.repo_dir, force_rescan=True)
        with self.assertRaises(DeployEngineError):
            eng2.install_packages(["direct-rm-pkg"])

    def test_interactive_gen_prompt_silent_and_preserve_on_reinstall(self):
        self._write_pkg(
            "gen-app",
            {
                "name": "gen-app",
                "version": "1.0.0",
                "platforms": ["linux", "macos"],
                "units": {"deploy.env": {"type": "env", "src": "files/deploy.env"}},
            },
            files={"files/deploy.env": "ADMIN_PASS=#GEN#\nHEX_KEY=#GEN:hex:8#\nPKG_TOKEN=#GEN:pkg:token#\n"},
        )
        eng = self._make_engine(non_interactive=False)
        eng.discover_packages(self.repo_dir)

        answers = iter(["", "custom-hex-123", "", "y"])
        self.assertTrue(EnvConfirmationGate.confirm_in_cli(eng, ["gen-app"], input_fn=lambda _p: next(answers)))
        preset_path = eng.env_manager.get_local_preset_path("gen-app")
        with open(preset_path, "r", encoding="utf-8") as fh:
            preset_text = fh.read()
        self.assertNotIn("ADMIN_PASS=#GEN#", preset_text)
        self.assertIn("HEX_KEY=custom-hex-123", preset_text)
        self.assertIn("#GEN:pkg:token#", preset_text)

        # Тихий режим (--yes): автогенерация без интерактива и сохранение значений при повторной установке
        os.remove(preset_path)
        eng_silent = self._make_engine(non_interactive=True)
        eng_silent.discover_packages(self.repo_dir, force_rescan=True)
        eng_silent.install_packages(["gen-app"])
        sys_env = os.path.join(self.sb_dir, "etc", "default", "de_gen-app", "gen-app.env")
        with open(sys_env, "r", encoding="utf-8") as fh:
            first_content = fh.read()
        self.assertNotIn("#GEN#", first_content)
        self.assertNotIn("#GEN:hex:8#", first_content)
        self.assertIn("#GEN:pkg:token#", first_content)

        eng_silent.install_packages(["gen-app"])
        with open(sys_env, "r", encoding="utf-8") as fh:
            self.assertEqual(first_content, fh.read())

    def test_live_env_apply_policies_macos_plist_and_editor_diff(self):
        self._write_pkg(
            "svc-app",
            {
                "name": "svc-app",
                "version": "1.0.0",
                "platforms": ["linux", "macos"],
                "units": {
                    "deploy.env": {"type": "env", "src": "files/deploy.env"},
                    "svc-app.service": {"type": "service", "src": "files/svc-app.service"},
                },
            },
            files={
                "files/deploy.env": "APP_PORT=8080\n",
                "files/svc-app.service": (
                    "[Unit]\nDescription=Demo\n[Service]\n"
                    "EnvironmentFile=/etc/default/de_svc-app/svc-app.env\n"
                    "ExecStart=/usr/bin/true\n[Install]\nWantedBy=multi-user.target\n"
                ),
            },
        )
        eng = self._make_engine(sandbox_os="debian", non_interactive=True)
        eng.discover_packages(self.repo_dir)
        eng.install_packages(["svc-app"])

        recorded = []
        with patch.object(eng.hook_executor, "run_hook", side_effect=lambda name, cmds, _p, _b: recorded.append((name, cmds))):
            res = EnvReloadService(eng).apply_env_and_reload("svc-app")
            self.assertTrue(res["ok"])
            self.assertEqual(res["action"], "restart")
            self.assertEqual(res["units"], ["svc-app.service"])
            self.assertTrue(any("systemctl restart svc-app.service" in str(c) for _, c in recorded))

            eng.registry.get("svc-app")["on_env_change"] = "none"
            self.assertEqual(EnvReloadService(eng).trigger_on_env_change("svc-app")["action"], "none")
            eng.registry.get("svc-app")["on_env_change"] = {"action": "command", "command": "echo ok"}
            self.assertEqual(EnvReloadService(eng).trigger_on_env_change("svc-app")["action"], "command")
            eng.registry.get("svc-app")["on_env_change"] = "apply"
            self.assertEqual(EnvReloadService(eng).trigger_on_env_change("svc-app")["action"], "apply")
            eng.registry.get("svc-app")["on_env_change"] = None

        def fake_editor(cmd):
            with open(cmd[-1], "a", encoding="utf-8") as fh:
                fh.write("NEW_KEY=1\n")
            return SimpleNamespace(returncode=0)

        with patch.dict(os.environ, {"EDITOR": "true"}), patch.object(EnvReloadService, "apply_env_and_reload") as mock_reload:
            ed = EnvConfigEditor(eng, runner=fake_editor)
            self.assertTrue(ed.open_config("svc-app", apply_after=False))
            mock_reload.assert_not_called()
            self.assertTrue(ed.open_config("svc-app", apply_after=True))
            mock_reload.assert_called_once()

        # macOS: обновление EnvironmentVariables в .plist и launchctl unload/load
        sb_mac = os.path.join(self.tmp, "sb_mac")
        eng_mac = self._make_engine(sandbox_os="macos", non_interactive=True, sb_dir=sb_mac)
        eng_mac.discover_packages(self.repo_dir)
        eng_mac.install_packages(["svc-app"])
        mac_env = os.path.join(eng_mac.env_manager.get_env_dir("svc-app"), "svc-app.env")
        with open(mac_env, "w", encoding="utf-8") as fh:
            fh.write("APP_PORT=9090\n")
        mac_cmds = []
        with patch.object(eng_mac.hook_executor, "run_hook", side_effect=lambda _n, c, _p, _b: mac_cmds.extend(c if isinstance(c, list) else [c])):
            res_mac = EnvReloadService(eng_mac).apply_env_and_reload("svc-app")
        self.assertTrue(res_mac["ok"])
        self.assertEqual(res_mac["action"], "restart")
        self.assertTrue(any("launchctl unload" in c for c in mac_cmds))
        self.assertTrue(any("launchctl load" in c for c in mac_cmds))
        plist_files = [f for f in (eng_mac.state_repo.get_installed_package("svc-app") or {}).get("files", []) if f.endswith(".plist")]
        self.assertTrue(plist_files)
        with open(plist_files[0], "rb") as pf:
            self.assertEqual(plistlib.load(pf)["EnvironmentVariables"]["APP_PORT"], "9090")


if __name__ == "__main__":
    unittest.main()
