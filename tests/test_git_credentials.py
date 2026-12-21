"""
Модульные тесты автоматического получения GitHub-токена из `git credential fill` (v4.2.0):
- извлечение токена с GIT_TERMINAL_PROMPT=0 и fallback на SUDO_USER со сбросом привилегий;
- отключение через DE_DISABLE_GIT_CREDENTIAL;
- приоритет ENV[token_env] -> git credential fill и кэширование на клиенте;
- авто-fallback на GitHub Releases API при HTTP 401/403/404 для приватных репозиториев;
- изоляция сторонних HTTP-репозиториев от GitHub-токена.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace
from unittest import mock

DE_FILES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "files")
if DE_FILES_DIR not in sys.path:
    sys.path.insert(0, DE_FILES_DIR)

from lib.repo.git_credential_resolver import GitCredentialResolver
from lib.repo.github_release_client import GitHubReleaseClient
from lib.repo.repo_config_store import RepoConfigStore
from lib.repo.repo_manager import RepoManager


def _make_response(body: bytes, etag: str = '"etag-1"'):
    """Создаёт контекстный менеджер HTTP-ответа без объявления лишнего класса."""
    resp = mock.MagicMock()
    resp.read.return_value = body
    resp.headers = {"ETag": etag}
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def _http_error(url: str, code: int, reason: str = "Not Found") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(b""))


class TestGitCredentialAutoAuth(unittest.TestCase):
    """Тесты GitCredentialResolver, GitHubReleaseClient и RepoManager для автоавторизации."""

    def test_fill_from_git_parses_password_and_sets_noninteractive_env(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return subprocess.CompletedProcess(
                cmd, 0, stdout="protocol=https\nhost=github.com\nusername=x-access-token\npassword=tok_git_123\n", stderr=""
            )

        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("lib.repo.git_credential_resolver.shutil.which", return_value="/usr/bin/git"):
                with mock.patch("lib.repo.git_credential_resolver.subprocess.run", side_effect=fake_run):
                    token = GitCredentialResolver.fill_from_git("github.com")

        self.assertEqual(token, "tok_git_123")
        self.assertEqual(captured["cmd"], ["/usr/bin/git", "credential", "fill"])
        self.assertEqual(captured["kwargs"]["input"], "protocol=https\nhost=github.com\n\n")
        self.assertEqual(captured["kwargs"]["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(captured["kwargs"]["env"]["GCM_INTERACTIVE"], "never")

    def test_fill_from_git_falls_back_to_sudo_user_with_privilege_drop(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no creds for root")
            return subprocess.CompletedProcess(cmd, 0, stdout="username=dev\npassword=tok_sudo_456\n", stderr="")

        fake_pw = SimpleNamespace(pw_name="operator", pw_uid=1001, pw_gid=1001, pw_dir="/home/operator")
        with mock.patch.dict(os.environ, {"SUDO_USER": "operator"}, clear=True):
            with mock.patch("lib.repo.git_credential_resolver.os.geteuid", return_value=0):
                with mock.patch("lib.repo.git_credential_resolver.pwd.getpwnam", return_value=fake_pw):
                    with mock.patch("lib.repo.git_credential_resolver.shutil.which", return_value="/usr/bin/git"):
                        with mock.patch("lib.repo.git_credential_resolver.subprocess.run", side_effect=fake_run):
                            token = GitCredentialResolver.fill_from_git("github.com")

        self.assertEqual(token, "tok_sudo_456")
        self.assertEqual(len(calls), 2)
        self.assertNotIn("user", calls[0])
        self.assertEqual(calls[1]["user"], 1001)
        self.assertEqual(calls[1]["group"], 1001)
        self.assertEqual(calls[1]["env"]["HOME"], "/home/operator")
        self.assertEqual(calls[1]["env"]["USER"], "operator")

    def test_disable_git_credential_env_blocks_fallback(self):
        with mock.patch.dict(os.environ, {"DE_DISABLE_GIT_CREDENTIAL": "true"}, clear=True):
            with mock.patch("lib.repo.git_credential_resolver.subprocess.run") as run_mock:
                self.assertIsNone(GitCredentialResolver.fill_from_git("github.com"))
                run_mock.assert_not_called()

    def test_env_token_has_priority_over_git_credential(self):
        seen_auth = []

        def opener(req, timeout=30):
            seen_auth.append((req.full_url, req.get_header("Authorization")))
            if "/releases/tags/" in req.full_url:
                meta = {"assets": [{"name": "index.json", "url": "https://api.github.com/repos/org/r/releases/assets/1"}]}
                return _make_response(json.dumps(meta).encode("utf-8"))
            return _make_response(b'{"packages": {}}')

        client = GitHubReleaseClient(opener=opener)
        with mock.patch.dict(os.environ, {"MY_GH_TOKEN": "tok_env_999"}, clear=True):
            with mock.patch.object(GitCredentialResolver, "fill_from_git", return_value="tok_git_ignored") as git_mock:
                data, _, not_mod = client.fetch_github_asset("org/r", "repo", "index.json", token_env="MY_GH_TOKEN")

        self.assertFalse(not_mod)
        self.assertEqual(data, b'{"packages": {}}')
        git_mock.assert_not_called()
        self.assertTrue(all(auth == "Bearer tok_env_999" for _, auth in seen_auth))

    def test_empty_token_env_falls_back_to_git_and_caches_token(self):
        def opener(req, timeout=30):
            if "/releases/tags/" in req.full_url:
                meta = {"assets": [{"name": "index.json", "url": "https://api.github.com/repos/org/r/releases/assets/2"}]}
                return _make_response(json.dumps(meta).encode("utf-8"))
            self.assertEqual(req.get_header("Authorization"), "Bearer tok_cached_777")
            return _make_response(b'{"packages": {}}')

        client = GitHubReleaseClient(opener=opener)
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch.object(GitCredentialResolver, "fill_from_git", return_value="tok_cached_777") as git_mock:
                client.fetch_github_asset("org/r", "repo", "index.json", token_env="GITHUB_TOKEN")
                client.fetch_github_asset("org/r", "repo", "index.json", token_env="GITHUB_TOKEN")

        self.assertEqual(git_mock.call_count, 1)

    def test_public_repo_without_token_env_never_calls_git_credential(self):
        urls = []

        def opener(req, timeout=30):
            urls.append(req.full_url)
            return _make_response(b'{"packages": {}}')

        client = GitHubReleaseClient(opener=opener)
        with mock.patch.object(GitCredentialResolver, "fill_from_git") as git_mock:
            data, _, _ = client.fetch_github_asset("org/pub", "repo", "index.json", token_env=None)

        self.assertEqual(data, b'{"packages": {}}')
        self.assertEqual(urls, ["https://github.com/org/pub/releases/download/repo/index.json"])
        git_mock.assert_not_called()

    def test_private_repo_without_token_env_retries_api_on_404(self):
        calls = []

        def opener(req, timeout=30):
            calls.append((req.full_url, req.get_header("Authorization")))
            if req.full_url.startswith("https://github.com/"):
                raise _http_error(req.full_url, 404)
            if "/releases/tags/" in req.full_url:
                meta = {"assets": [{"name": "index.json", "url": "https://api.github.com/repos/org/priv/releases/assets/9"}]}
                return _make_response(json.dumps(meta).encode("utf-8"))
            return _make_response(b'{"packages": {"demo": []}}')

        client = GitHubReleaseClient(opener=opener)
        with mock.patch.object(GitCredentialResolver, "fill_from_git", return_value="tok_priv_111") as git_mock:
            data, _, _ = client.fetch_github_asset("org/priv", "repo", "index.json", token_env=None)

        self.assertEqual(data, b'{"packages": {"demo": []}}')
        self.assertEqual(git_mock.call_count, 1)
        self.assertEqual(calls[0][1], None)
        self.assertEqual(calls[1][1], "Bearer tok_priv_111")
        self.assertEqual(calls[2][1], "Bearer tok_priv_111")

    def test_repo_manager_github_direct_url_404_fallback_and_http_isolation(self):
        seen_http_auth = []

        def opener(req, timeout=30):
            if req.full_url.startswith("https://packages.example.com/"):
                seen_http_auth.append(req.get_header("Authorization"))
                return _make_response(b'{"packages": {}}')
            if req.full_url.startswith("https://github.com/"):
                raise _http_error(req.full_url, 404)
            if "/releases/tags/" in req.full_url:
                meta = {"assets": [{"name": "demo-1.0.0.depkg", "url": "https://api.github.com/repos/org/priv/releases/assets/5"}]}
                return _make_response(json.dumps(meta).encode("utf-8"))
            return _make_response(b"ARCHIVE_BYTES")

        with tempfile.TemporaryDirectory(prefix="de_git_creds_") as tmp:
            store = RepoConfigStore(
                repos_file=os.path.join(tmp, "repos.json"),
                cache_dir=os.path.join(tmp, "cache"),
            )
            client = GitHubReleaseClient(opener=opener)
            mgr = RepoManager(store=store, client=client)

            gh_repo = {"name": "priv", "type": "github", "repo": "org/priv", "tag": "repo"}
            gh_entry = {
                "filename": "demo-1.0.0.depkg",
                "asset_name": "demo-1.0.0.depkg",
                "url": "https://github.com/org/priv/releases/download/repo/demo-1.0.0.depkg",
            }
            http_repo = {"name": "ext", "type": "http", "url": "https://packages.example.com", "token_env": "EXT_TOKEN"}

            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(GitCredentialResolver, "fill_from_git", return_value="tok_gh_secret"):
                    blob = mgr._download_archive_bytes(gh_repo, gh_entry)
                    mgr.update_repo(http_repo)

        self.assertEqual(blob, b"ARCHIVE_BYTES")
        self.assertEqual(seen_http_auth, [None])

    def test_github_latest_tag_routes_and_atomic_file_replace(self):
        from lib.core.execution_context import ExecutionContext
        from lib.installer.file_installer import FileInstaller

        seen_api = []

        def api_opener(req, timeout=30):
            seen_api.append(req.full_url)
            if req.full_url.endswith("/releases/latest"):
                meta = {"assets": [{"name": "index.json", "url": "https://api.github.com/repos/org/eng/releases/assets/99"}]}
                return _make_response(json.dumps(meta).encode("utf-8"))
            return _make_response(b'{"schema_version": 2, "packages": {"deploy-engine": []}}')

        client_api = GitHubReleaseClient(opener=api_opener)
        with mock.patch.dict(os.environ, {"GH_TOK": "tok_latest"}, clear=True):
            data, _, _ = client_api.fetch_github_asset("org/eng", "latest", "index.json", token_env="GH_TOK")
        self.assertIn(b"deploy-engine", data)
        self.assertEqual(seen_api[0], "https://api.github.com/repos/org/eng/releases/latest")

        seen_pub = []
        client_pub = GitHubReleaseClient(opener=lambda req, timeout=30: (seen_pub.append(req.full_url) or _make_response(b"{}")))
        client_pub.fetch_github_asset("org/eng", "latest", "index.json", token_env=None)
        self.assertEqual(seen_pub[0], "https://github.com/org/eng/releases/latest/download/index.json")

        # Атомарная замена одиночного файла через os.replace (создаёт новый inode)
        with tempfile.TemporaryDirectory(prefix="de_atomic_") as tmp:
            src = os.path.join(tmp, "src.sh")
            dst = os.path.join(tmp, "dst.sh")
            with open(src, "w", encoding="utf-8") as f:
                f.write("#!/usr/bin/env bash\necho new\n")
            with open(dst, "w", encoding="utf-8") as f:
                f.write("#!/usr/bin/env bash\necho old\n")
            old_ino = os.stat(dst).st_ino
            inst = FileInstaller(context=ExecutionContext(non_interactive=True))
            inst.install_file(src, dst, mode=0o755, unit_type="script")
            self.assertNotEqual(os.stat(dst).st_ino, old_ino)
            self.assertFalse(os.path.exists(f"{dst}.de_tmp"))
            self.assertIn("echo new", open(dst, encoding="utf-8").read())

    def test_update_all_continues_on_single_repo_error_and_fails_when_all_fail(self):
        from lib.core.deploy_engine_error import DeployEngineError

        def opener(req, timeout=30):
            if "/releases/latest" in req.full_url:
                raise _http_error(req.full_url, 404)
            return _make_response(b'{"schema_version": 2, "packages": {"pkg-a": []}}')

        with tempfile.TemporaryDirectory(prefix="de_upd_all_") as tmp:
            store = RepoConfigStore(
                repos_file=os.path.join(tmp, "repos.json"),
                cache_dir=os.path.join(tmp, "cache"),
            )
            store.add_repo("good1", "github:org/p1", tag="repo-test", priority=120)
            store.add_repo("broken", "github:org/eng", tag="latest", priority=110)
            store.add_repo("good2", "github:org/p2", tag="repo", priority=100)
            mgr = RepoManager(store=store, client=GitHubReleaseClient(opener=opener))
            logs = []
            with mock.patch.object(GitCredentialResolver, "fill_from_git", return_value="tok_test"):
                res = mgr.update_all(log_fn=logs.append)
            by_name = {r["name"]: r for r in res}
            self.assertEqual(by_name["good1"]["status"], "updated")
            self.assertEqual(by_name["good2"]["status"], "updated")
            self.assertEqual(by_name["broken"]["status"], "error")
            self.assertIn("latest", by_name["broken"]["error"])
            self.assertTrue(any("ошибка обновления" in line for line in logs))

            # Если упали все включённые репозитории — поднимается ошибка
            store.remove_repo("good1")
            store.remove_repo("good2")
            with mock.patch.object(GitCredentialResolver, "fill_from_git", return_value="tok_test"):
                with self.assertRaises(DeployEngineError) as ctx:
                    mgr.update_all()
            self.assertIn("стабильный релиз 'latest' не найден", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
