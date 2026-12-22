"""
Юнит-тесты для удаленных команд repo/update (--remote), пропуска лишнего SCP,
интерактивного TTY в SSHClient и создания каталога servers (1777) в manifest.json.
"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "files"))

from lib.config import _should_suppress_stderr_warning
from lib.core.cli_dispatcher import dispatch_cli
from lib.core.deploy_engine_error import DeployEngineError
from lib.core.engine import Engine
from lib.core.execution_context import ExecutionContext
from lib.remote.remote_cmd_builder import collect_local_sync_items
from lib.remote.remote_deployer import RemoteDeployer
from lib.remote.ssh_client import SSHClient
from main import build_parser, resolve_mode_and_targets


class TestRemoteRepoAndServers(unittest.TestCase):
    """Тесты --remote repo/update, SSHClient TTY и декларативного каталога servers (1777)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="de_remote_repo_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_fake_ssh(self, engine_installed_at="/opt/de_deploy-engine/files"):
        cmds = []
        scps = []

        def run_command(command: str, capture_output: bool = False):
            cmds.append(command)
            stdout = f"{engine_installed_at}\n" if ("__MISSING__" in command and engine_installed_at) else "__MISSING__\n"
            return subprocess.CompletedProcess(args=["ssh"], returncode=0, stdout=stdout, stderr="")

        def scp_file(local_path: str, remote_path: str):
            scps.append((local_path, remote_path))

        fake = type(
            "FakeSSH",
            (),
            {"target_host": "vps01", "run_command": staticmethod(run_command), "scp_file": staticmethod(scp_file)},
        )()
        return fake, cmds, scps

    def test_dispatch_cli_remote_repo_and_update_without_local_root(self):
        parser = build_parser()
        args = parser.parse_args([
            "--remote", "vps01", "repo", "add", "test", "github:org/deploy-packages",
            "--tag", "repo-test", "--priority", "110", "--token-env", "DE_GITHUB_TOKEN",
        ])
        action, targets = resolve_mode_and_targets(args)
        self.assertEqual(action, "repo")
        self.assertEqual(targets, ["add", "test", "github:org/deploy-packages"])

        fake_ssh, cmds, scps = self._make_fake_ssh()
        ctx = ExecutionContext(remote="vps01", non_interactive=True)
        with mock.patch("lib.core.cli_dispatcher.RemoteDeployer") as mock_rd:
            mock_rd.return_value = RemoteDeployer("vps01", ctx, ssh_client=fake_ssh)
            dispatch_cli(action, targets, args, ctx, parser)

        self.assertEqual(scps, [])
        repo_cmds = [c for c in cmds if " repo " in c]
        self.assertEqual(len(repo_cmds), 1)
        cmd = repo_cmds[0]
        self.assertIn("add test github:org/deploy-packages", cmd)
        self.assertIn("--tag repo-test", cmd)
        self.assertIn("--priority 110", cmd)
        self.assertIn("--token-env DE_GITHUB_TOKEN", cmd)
        self.assertIn('SUDO=$([ "$(id -u)" -eq 0 ]', cmd)
        self.assertNotIn("--rescan", cmd)

        # Проверка удаленного update
        upd_args = parser.parse_args(["--remote", "vps01", "update", "--json"])
        u_act, u_targets = resolve_mode_and_targets(upd_args)
        u_ctx = ExecutionContext(remote="vps01", json_output=True)
        with mock.patch("lib.core.cli_dispatcher.RemoteDeployer") as mock_rd2:
            mock_rd2.return_value = RemoteDeployer("vps01", u_ctx, ssh_client=fake_ssh)
            dispatch_cli(u_act, u_targets, upd_args, u_ctx, parser)
        self.assertTrue(any(" update --json" in c for c in cmds))

    def test_remote_repo_blocked_in_reduced_mode(self):
        fake_ssh, _, _ = self._make_fake_ssh(engine_installed_at=None)
        ctx = ExecutionContext(remote="vps01")
        deployer = RemoteDeployer("vps01", ctx, ssh_client=fake_ssh)
        for act in ("repo", "update"):
            with self.assertRaises(DeployEngineError):
                deployer.execute_remote(["list"] if act == "repo" else [], action=act)

    def test_collect_local_sync_items_skips_remote_repo_packages(self):
        import json as _json
        ctx = ExecutionContext(sandbox=True, sandbox_dir=os.path.join(self.tmp, "sb"))
        engine = Engine(ctx)
        repo_root = os.path.join(self.tmp, "pkgs")
        for pname in ("local-pkg", "remote-pkg"):
            pdir = os.path.join(repo_root, "core", pname)
            os.makedirs(pdir, exist_ok=True)
            with open(os.path.join(pdir, "manifest.json"), "w", encoding="utf-8") as fh:
                _json.dump({"name": pname, "version": "1.0.0", "units": {}}, fh)
        engine.discover_packages(search_roots=[repo_root], force_rescan=True)
        engine.registry.get("remote-pkg")["repo_name"] = "main"
        engine.registry.get("remote-pkg")["source"] = "repo"

        pkg_dirs, env_files = collect_local_sync_items(
            ["local-pkg", "remote-pkg"], engine, os.path.join(self.tmp, "no_env")
        )
        self.assertIn(os.path.join("core", "local-pkg"), pkg_dirs)
        self.assertNotIn(os.path.join("core", "remote-pkg"), pkg_dirs)
        self.assertEqual(env_files, {})

    def test_ssh_client_interactive_tty_and_quiet_remote_warning(self):
        client = SSHClient("admin@203.0.113.10:2222")
        batch_cmd = client._build_ssh_cmd("echo ok", interactive=False)
        self.assertIn("BatchMode=yes", batch_cmd)
        self.assertNotIn("-t", batch_cmd)

        tty_cmd = client._build_ssh_cmd("sudo python3 main.py update", interactive=True)
        self.assertIn("-t", tty_cmd)
        self.assertNotIn("BatchMode=yes", tty_cmd)

        with mock.patch.object(sys, "argv", ["deploy-engine", "--remote", "vps01", "repo", "list"]):
            self.assertTrue(_should_suppress_stderr_warning())
        with mock.patch.object(sys, "argv", ["deploy-engine", "--remote=vps01", "update"]):
            self.assertTrue(_should_suppress_stderr_warning())

    def test_manifest_creates_servers_dir_with_sticky_bit(self):
        pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        sb_dir = os.path.join(self.tmp, "self_sb")
        ctx = ExecutionContext(non_interactive=True, sandbox=True, sandbox_os="debian", sandbox_dir=sb_dir)
        engine = Engine(context=ctx)
        engine.load_manifest_recursive(os.path.join(pkg_root, "manifest.json"))
        engine.install_packages(["deploy-engine"])

        servers_dir = os.path.join(sb_dir, "var/lib/de_deploy-engine/servers")
        self.assertTrue(os.path.isdir(servers_dir))
        self.assertEqual(stat.S_IMODE(os.stat(servers_dir).st_mode), 0o1777)


if __name__ == "__main__":
    unittest.main()
