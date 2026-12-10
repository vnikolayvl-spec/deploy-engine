"""
Модульные тесты v3.2.0 (часть 2):
- Пакеты-архивы (.depkg / .tar.gz): индексация без распаковки, защита от path-traversal/symlink-escape,
  прямая установка, снимок manifest.json для автономного удаления и unit_hashes в state.json.
- Репозитории пакетов: repos.json (запрет сырых токенов), repo build, мульти-источниковое разрешение
  по SemVer/priority и repo/pkg, HTTP ETag/304, проверка SHA-256 и GitHub Releases (Способ А/Б).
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
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

FILES_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "files"))
if FILES_DIR not in sys.path:
    sys.path.insert(0, FILES_DIR)

import main as cli_main
from lib.core.deploy_engine_error import DeployEngineError
from lib.core.engine import Engine
from lib.core.execution_context import ExecutionContext
from lib.discovery.archive_package_loader import ArchivePackageLoader
from lib.repo.github_release_client import GitHubReleaseClient
from lib.repo.repo_config_store import RepoConfigStore
from lib.repo.repo_index_builder import RepoIndexBuilder
from lib.repo.repo_manager import RepoManager


def _create_pkg_archive(dest_path, pkg_name, version="1.0.0", files=None, prefix=None):
    """Создаёт корректный .depkg или .tar.gz архив пакета с manifest.json."""
    manifest = {
        "name": pkg_name,
        "version": version,
        "desc": f"Архивный пакет {pkg_name}",
        "platforms": ["linux", "macos"],
        "units": {
            "bin": {"src": "files/app.sh", "dest": f"/usr/local/bin/{pkg_name}", "mode": "0755"}
        },
        "unit_effects": {"bin": "none"},
    }
    root = prefix if prefix is not None else pkg_name
    payload_files = files or {"files/app.sh": f"#!/usr/bin/env bash\necho {pkg_name}-{version}\n"}
    with tarfile.open(dest_path, "w:gz") as tf:
        mf_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
        ti = tarfile.TarInfo(name=f"{root}/manifest.json" if root else "manifest.json")
        ti.size = len(mf_bytes)
        ti.mode = 0o644
        tf.addfile(ti, io.BytesIO(mf_bytes))
        for rel, content in payload_files.items():
            raw = content.encode("utf-8")
            fi = tarfile.TarInfo(name=f"{root}/{rel}" if root else rel)
            fi.size = len(raw)
            fi.mode = 0o755 if rel.endswith(".sh") else 0o644
            tf.addfile(fi, io.BytesIO(raw))
    return dest_path


class TestV32ArchivesAndRepos(unittest.TestCase):
    """Тесты архивных пакетов .depkg/.tar.gz, unit_hashes и мульти-репозиториев."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="de_v32_arch_repo_")
        self.sb_dir = os.path.join(self.tmp, "sandbox")
        os.makedirs(self.sb_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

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

    def test_archive_index_security_direct_install_unit_hashes_and_autonomous_uninstall(self):
        arch_dir = os.path.join(self.tmp, "archives")
        os.makedirs(arch_dir, exist_ok=True)
        depkg = _create_pkg_archive(os.path.join(arch_dir, "arch-demo-1.2.0.depkg"), "arch-demo", "1.2.0")
        _create_pkg_archive(os.path.join(arch_dir, "tar-demo-1.0.0.tar.gz"), "tar-demo", "1.0.0")

        # Проверка индексации без распаковки и валидации кэша по (mtime, size)
        eng = self._make_engine()
        eng.discover_packages(arch_dir)
        self.assertTrue(eng.registry.has("arch-demo"))
        self.assertTrue(eng.registry.has("tar-demo"))
        self.assertTrue(eng.registry.get("arch-demo")["is_archive"])
        self.assertTrue(ArchivePackageLoader.is_cached_archive_valid(eng.registry.get("arch-demo")))

        # Защита от path-traversal и symlink-escape
        evil_trav = os.path.join(self.tmp, "evil_trav.depkg")
        with tarfile.open(evil_trav, "w:gz") as tf:
            ti = tarfile.TarInfo(name="../escape.txt")
            ti.size = 2
            tf.addfile(ti, io.BytesIO(b"no"))
        with self.assertRaises(DeployEngineError):
            ArchivePackageLoader.safe_extract(evil_trav, os.path.join(self.tmp, "out1"))

        evil_sym = os.path.join(self.tmp, "evil_sym.depkg")
        with tarfile.open(evil_sym, "w:gz") as tf:
            ti = tarfile.TarInfo(name="pkg/bad_link")
            ti.type = tarfile.SYMTYPE
            ti.linkname = "/etc/passwd"
            tf.addfile(ti)
        with self.assertRaises(DeployEngineError):
            ArchivePackageLoader.safe_extract(evil_sym, os.path.join(self.tmp, "out2"))

        # Прямая установка .depkg, проверка unit_hashes и сохранённого manifest.json
        eng_direct = self._make_engine()
        eng_direct.install_packages([depkg])
        installed_bin = os.path.join(self.sb_dir, "usr", "local", "bin", "arch-demo")
        self.assertTrue(os.path.isfile(installed_bin))

        st = eng_direct.state_repo.get_installed_package("arch-demo")
        self.assertIsNotNone(st)
        self.assertEqual(st["version"], "1.2.0")
        self.assertIn("bin", st.get("unit_hashes", {}))
        self.assertEqual(len(st["unit_hashes"]["bin"]), 64)
        saved_mf = os.path.join(self.sb_dir, "var", "lib", "de_arch-demo", "manifest.json")
        self.assertTrue(os.path.isfile(saved_mf))

        # Удаляем исходный .depkg и убеждаемся, что uninstall работает по снимку manifest.json
        os.remove(depkg)
        eng_un = self._make_engine()
        eng_un.uninstall_package("arch-demo")
        self.assertFalse(os.path.exists(installed_bin))
        self.assertIsNone(eng_un.state_repo.get_installed_package("arch-demo"))

    def test_repo_config_security_build_and_multi_source_resolution(self):
        store = RepoConfigStore(
            repos_file=os.path.join(self.tmp, "repos.json"),
            cache_dir=os.path.join(self.tmp, "cache"),
        )
        # Сырой токен в --token-env запрещён
        with self.assertRaises(DeployEngineError):
            store.add_repo("bad", "github:org/repo", token_env="ghp_1234567890secret")

        repo_low = os.path.join(self.tmp, "repo_low")
        repo_high = os.path.join(self.tmp, "repo_high")
        os.makedirs(repo_low)
        os.makedirs(repo_high)
        _create_pkg_archive(os.path.join(repo_low, "demo-1.0.0.depkg"), "demo", "1.0.0")
        _create_pkg_archive(os.path.join(repo_low, "demo-2.0.0.depkg"), "demo", "2.0.0")
        _create_pkg_archive(os.path.join(repo_low, "same-1.0.0.depkg"), "same", "1.0.0")
        _create_pkg_archive(os.path.join(repo_high, "demo-1.0.0.depkg"), "demo", "1.0.0")
        _create_pkg_archive(os.path.join(repo_high, "same-1.0.0.depkg"), "same", "1.0.0")

        built_low = RepoIndexBuilder.build_index(repo_low)
        RepoIndexBuilder.build_index(repo_high)
        self.assertEqual(built_low["index"]["packages"]["demo"][0]["version"], "2.0.0")
        self.assertEqual(built_low["index"]["packages"]["demo"][0]["patches"], [])

        store.add_repo("r_low", repo_low, priority=50)
        store.add_repo("r_high", repo_high, priority=200)
        mgr = RepoManager(store=store)
        res = mgr.update_all()
        self.assertEqual(len(res), 2)

        best, by_key = mgr.collect_candidates()
        self.assertEqual(best["demo"]["version"], "2.0.0")
        self.assertEqual(best["demo"]["repo_name"], "r_low")
        self.assertEqual(best["same"]["repo_name"], "r_high")
        self.assertIn("r_low/same", by_key)
        self.assertIn("r_high/same", by_key)

    def test_http_repo_etag_304_sha256_mismatch_and_github_modes(self):
        srv_dir = os.path.join(self.tmp, "http_repo")
        os.makedirs(srv_dir)
        _create_pkg_archive(os.path.join(srv_dir, "net-app-1.1.0.depkg"), "net-app", "1.1.0")
        RepoIndexBuilder.build_index(srv_dir)
        etag_val = '"idx-v1"'

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def do_GET(self):
                rel = self.path.lstrip("/")
                full = os.path.join(srv_dir, rel)
                if not os.path.isfile(full):
                    self.send_response(404)
                    self.end_headers()
                    return
                if rel == "index.json" and self.headers.get("If-None-Match") == etag_val:
                    self.send_response(304)
                    self.end_headers()
                    return
                with open(full, "rb") as fh:
                    body = fh.read()
                self.send_response(200)
                if rel == "index.json":
                    self.send_header("ETag", etag_val)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            eng = self._make_engine()
            eng.repo_manager.store.add_repo("http_main", f"http://127.0.0.1:{port}/index.json", priority=120)
            r1 = eng.repo_manager.update_all()
            self.assertEqual(r1[0]["status"], "updated")
            r2 = eng.repo_manager.update_all()
            self.assertEqual(r2[0]["status"], "not_modified")

            eng.discover_packages(os.path.join(self.tmp, "empty_dir"))
            self.assertTrue(eng.registry.has("net-app"))
            eng.install_packages(["net-app"])
            self.assertTrue(os.path.isfile(os.path.join(self.sb_dir, "usr", "local", "bin", "net-app")))

            # Нарушение SHA-256 блокирует загрузку и очищает временный файл
            bad_pkg = dict(eng.registry.get("net-app"))
            bad_pkg["repo_entry"] = dict(bad_pkg["repo_entry"], sha256="0" * 64, filename="bad-check.depkg")
            with self.assertRaises(DeployEngineError):
                eng.repo_manager.ensure_package_archive(bad_pkg)
        finally:
            server.shutdown()
            server.server_close()

        # Проверка GitHubReleaseClient: приватный (Bearer API) и публичный (direct URL) режимы
        seen_reqs = []

        class _FakeResp:
            def __init__(self, body, headers=None):
                self._body = body
                self.headers = headers or {}

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        def fake_opener(req, timeout=30):
            seen_reqs.append((req.full_url, dict(req.header_items())))
            if "/releases/tags/repo" in req.full_url:
                meta = {"assets": [{"name": "index.json", "url": "https://api.github.com/repos/o/r/releases/assets/42"}]}
                return _FakeResp(json.dumps(meta).encode("utf-8"), {"ETag": '"gh1"'})
            return _FakeResp(b'{"schema_version":1,"packages":{}}', {"ETag": '"pub1"'})

        gh = GitHubReleaseClient(opener=fake_opener)
        with patch.dict(os.environ, {"DE_TEST_GH_TOKEN": "tok_secret_value"}):
            data, et, nm = gh.fetch_github_asset("o/r", "repo", "index.json", token_env="DE_TEST_GH_TOKEN")
            self.assertFalse(nm)
            self.assertEqual(et, '"gh1"')
            self.assertIn(b"packages", data)
            self.assertTrue(any(h.get("Authorization") == "Bearer tok_secret_value" for _, h in seen_reqs))

        seen_reqs.clear()
        data_pub, et_pub, _ = gh.fetch_github_asset("o/r", "pkg-v1.0.0", "pkg-1.0.0.depkg", token_env=None)
        self.assertEqual(et_pub, '"pub1"')
        self.assertIn("https://github.com/o/r/releases/download/pkg-v1.0.0/pkg-1.0.0.depkg", seen_reqs[0][0])

    def test_cli_parser_v32_commands(self):
        parser = cli_main.build_parser()
        a_repo = parser.parse_args(["repo", "add", "main", "github:org/pkgs", "--tag", "repo", "--priority", "150", "--token-env", "DE_GH"])
        action, targets = cli_main.resolve_mode_and_targets(a_repo)
        self.assertEqual(action, "repo")
        self.assertEqual(targets, ["add", "main", "github:org/pkgs"])
        self.assertEqual(a_repo.repo_priority, 150)
        self.assertEqual(a_repo.token_env, "DE_GH")

        a_upd = parser.parse_args(["update", "--json"])
        act_u, _ = cli_main.resolve_mode_and_targets(a_upd)
        self.assertEqual(act_u, "update")
        self.assertTrue(a_upd.json_output)

        a_cfg = parser.parse_args(["config", "demo", "--apply"])
        self.assertTrue(a_cfg.apply_env)
        a_cfg_no = parser.parse_args(["config", "demo", "--no-apply"])
        self.assertTrue(a_cfg_no.no_apply_env)


if __name__ == "__main__":
    unittest.main()
