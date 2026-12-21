"""
Модульные тесты поддержки категорий (category.json и вложенные подпапки)
в RepoIndexBuilder, RepoRegistryBridge и RepoManager.
"""
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

FILES_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "files"))
if FILES_DIR not in sys.path:
    sys.path.insert(0, FILES_DIR)

from lib.core.engine import Engine
from lib.core.execution_context import ExecutionContext
from lib.repo.repo_index_builder import RepoIndexBuilder


def _make_archive(dest_path: str, pkg_name: str, version: str = "1.0.0") -> str:
    """Создаёт минимальный валидный .depkg с manifest.json и одним исполняемым скриптом."""
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    manifest = {
        "name": pkg_name,
        "version": version,
        "desc": f"Пакет {pkg_name}",
        "platforms": ["linux", "macos"],
        "units": {
            "bin": {"src": "files/run.sh", "dest": f"/usr/local/bin/{pkg_name}", "mode": "0755"}
        },
        "unit_effects": {"bin": "none"},
    }
    script = f"#!/usr/bin/env bash\necho {pkg_name}-{version}\n".encode("utf-8")
    mf_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
    with tarfile.open(dest_path, "w:gz") as tf:
        ti = tarfile.TarInfo(name=f"{pkg_name}/manifest.json")
        ti.size = len(mf_bytes)
        ti.mode = 0o644
        tf.addfile(ti, io.BytesIO(mf_bytes))

        si = tarfile.TarInfo(name=f"{pkg_name}/files/run.sh")
        si.size = len(script)
        si.mode = 0o755
        tf.addfile(si, io.BytesIO(script))
    return dest_path


class TestRepoCategories(unittest.TestCase):
    """Проверка рекурсивной индексации категорий, регистрации папок и установки из иерархических репо."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="de_repo_cats_")
        self.sb_dir = os.path.join(self.tmp, "sandbox")
        self.dist_dir = os.path.join(self.tmp, "dist")
        os.makedirs(self.sb_dir, exist_ok=True)
        os.makedirs(self.dist_dir, exist_ok=True)
        self._build_sample_dist()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build_sample_dist(self):
        core_dir = os.path.join(self.dist_dir, "core")
        vpn_dir = os.path.join(self.dist_dir, "vpn-server")
        clients_dir = os.path.join(vpn_dir, "clients")
        ignored_dir = os.path.join(self.dist_dir, "_internal")
        for d in (core_dir, vpn_dir, clients_dir, ignored_dir):
            os.makedirs(d, exist_ok=True)

        with open(os.path.join(core_dir, "category.json"), "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "name": "core",
                    "title": "Ядро системы",
                    "desc": "Базовые библиотеки",
                    "order": 10,
                    "platforms": ["linux", "macos"],
                },
                fh,
                ensure_ascii=False,
            )
        with open(os.path.join(vpn_dir, "category.json"), "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "name": "vpn-server",
                    "title": "VPN-серверы",
                    "desc": "Туннели и шлюзы",
                    "order": 30,
                },
                fh,
                ensure_ascii=False,
            )

        _make_archive(os.path.join(core_dir, "core-lib-2.0.0.depkg"), "core-lib", "2.0.0")
        _make_archive(os.path.join(clients_dir, "vpn-cli-1.4.0.depkg"), "vpn-cli", "1.4.0")
        _make_archive(os.path.join(ignored_dir, "secret-1.0.0.depkg"), "secret", "1.0.0")

    def _make_engine(self):
        ctx = ExecutionContext(
            sandbox=True,
            sandbox_os="debian",
            sandbox_dir=self.sb_dir,
            non_interactive=True,
            json_output=True,
        )
        eng = Engine(context=ctx)
        eng.registry.cache_manager.cache_file_path = os.path.join(self.tmp, "packages_cache.json")
        return eng

    def test_repo_build_recursive_categories_and_asset_names(self):
        res = RepoIndexBuilder.build_index(self.dist_dir)
        self.assertEqual(res["package_count"], 2)
        self.assertEqual(res["category_count"], 3)

        idx = res["index"]
        self.assertNotIn("secret", idx["packages"])
        self.assertIn("core", idx["categories"])
        self.assertEqual(idx["categories"]["core"]["title"], "Ядро системы")
        self.assertEqual(idx["categories"]["core"]["order"], 10)
        self.assertIn("vpn-server", idx["categories"])
        self.assertIn("vpn-server/clients", idx["categories"])
        self.assertEqual(idx["categories"]["vpn-server/clients"]["title"], "clients")

        core_entry = idx["packages"]["core-lib"][0]
        self.assertEqual(core_entry["category"], "core")
        self.assertEqual(core_entry["url"], "core/core-lib-2.0.0.depkg")
        self.assertEqual(core_entry["asset_name"], "core-lib-2.0.0.depkg")

        cli_entry = idx["packages"]["vpn-cli"][0]
        self.assertEqual(cli_entry["category"], "vpn-server/clients")
        self.assertEqual(cli_entry["url"], "vpn-server/clients/vpn-cli-1.4.0.depkg")
        self.assertEqual(cli_entry["asset_name"], "vpn-cli-1.4.0.depkg")

    def test_local_repo_registers_category_folders_aliases_and_installs(self):
        RepoIndexBuilder.build_index(self.dist_dir)
        eng = self._make_engine()
        eng.repo_manager.store.add_repo("localcat", self.dist_dir, priority=120)
        res = eng.repo_manager.update_all()
        self.assertEqual(res[0]["status"], "updated")

        eng.discover_packages(os.path.join(self.tmp, "empty_dir"))

        self.assertIn("repo", eng.registry.folders)
        self.assertIn("repo/localcat", eng.registry.folders)
        self.assertIn("repo/localcat/core", eng.registry.folders)
        self.assertEqual(eng.registry.folders["repo/localcat/core"]["title"], "Ядро системы")
        self.assertIn("repo/localcat/vpn-server/clients", eng.registry.folders)

        self.assertEqual(eng.registry.get("core-lib")["folder_path"], "repo/localcat/core")
        self.assertEqual(eng.registry.get("core/core-lib")["name"], "core-lib")
        self.assertEqual(eng.registry.get("localcat/core/core-lib")["name"], "core-lib")
        self.assertEqual(eng.registry.get("vpn-server/clients/vpn-cli")["name"], "vpn-cli")

        eng.install_packages(["core/core-lib"])
        installed_bin = os.path.join(self.sb_dir, "usr", "local", "bin", "core-lib")
        self.assertTrue(os.path.isfile(installed_bin))

    def test_http_hierarchical_repo_sync_and_nested_install(self):
        RepoIndexBuilder.build_index(self.dist_dir)
        root_dir = self.dist_dir

        class QuietHandler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=root_dir, **kwargs)

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            eng = self._make_engine()
            eng.repo_manager.store.add_repo(
                "httprepo",
                f"http://127.0.0.1:{port}/index.json",
                priority=110,
            )
            res = eng.repo_manager.update_all()
            self.assertEqual(res[0]["status"], "updated")
            eng.discover_packages(os.path.join(self.tmp, "empty_dir"))

            self.assertEqual(eng.registry.get("vpn-cli")["folder_path"], "repo/httprepo/vpn-server/clients")
            eng.install_packages(["vpn-server/clients/vpn-cli"])
            installed_bin = os.path.join(self.sb_dir, "usr", "local", "bin", "vpn-cli")
            self.assertTrue(os.path.isfile(installed_bin))
        finally:
            server.shutdown()
            server.server_close()

    def test_empty_categories_hidden_in_index_bridge_and_tui_tree(self):
        from lib.repo.repo_registry_bridge import RepoRegistryBridge
        from lib.ui.package_tree import InfrastructureTree

        empty_dir = os.path.join(self.dist_dir, "empty-cat")
        os.makedirs(empty_dir, exist_ok=True)
        with open(os.path.join(empty_dir, "category.json"), "w", encoding="utf-8") as fh:
            json.dump({"name": "empty-cat", "title": "Пустая категория", "order": 50}, fh, ensure_ascii=False)

        res = RepoIndexBuilder.build_index(self.dist_dir)
        self.assertNotIn("empty-cat", res["index"]["categories"])

        # В удалённом индексе категория с несовместимым под текущую ОС пакетом также скрывается
        idx_sample = {
            "categories": {
                "linux-only": {"name": "linux-only", "title": "Только Linux", "order": 10},
                "mac-ok": {"name": "mac-ok", "title": "Для macOS", "order": 20},
            },
            "packages": {
                "lin-tool": [{"version": "1.0.0", "target": "linux-x86_64", "abi": "abi3", "category": "linux-only"}],
                "mac-tool": [{"version": "1.0.0", "target": "darwin-arm64", "abi": "abi3", "category": "mac-ok"}],
            },
        }
        repos = [{"name": "r1", "type": "github", "priority": 100, "enabled": True}]
        _, _, folders_meta = RepoRegistryBridge.collect_candidates(
            repos, lambda _name: idx_sample, host_target="darwin-arm64", host_py=(3, 11)
        )
        self.assertIn("repo/r1/mac-ok", folders_meta)
        self.assertNotIn("repo/r1/linux-only", folders_meta)

        # В TUI-дереве ветки без видимых пакетов (включая вложенные) не монтируются
        self.assertFalse(InfrastructureTree._has_visible_packages({"folders": {}, "packages": {}, "active": True}))
        self.assertFalse(
            InfrastructureTree._has_visible_packages(
                {"folders": {"sub": {"folders": {}, "packages": {}, "active": True}}, "packages": {}, "active": True}
            )
        )
        self.assertTrue(
            InfrastructureTree._has_visible_packages(
                {
                    "folders": {"sub": {"folders": {}, "packages": {"p1": ("p1", {"active": True})}, "active": True}},
                    "packages": {},
                    "active": True,
                }
            )
        )


if __name__ == "__main__":
    unittest.main()
