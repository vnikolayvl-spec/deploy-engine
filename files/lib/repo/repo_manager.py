"""
Менеджер мульти-источниковых репозиториев:
- обновляет кэшированные index.json из local, HTTP и GitHub Releases источников с ETag;
- объединяет пакеты с разрешением конфликтов по SemVer (при равенстве — по priority) и поддержкой repo/pkg;
- скачивает архивы .depkg в кэш с обязательной проверкой SHA-256 до распаковки.
"""
import json
import os
import shutil
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from lib.core.deploy_engine_error import DeployEngineError
from lib.repo.github_release_client import GitHubReleaseClient
from lib.repo.repo_config_store import RepoConfigStore
from lib.repo.repo_index_builder import RepoIndexBuilder
from lib.repo.repo_registry_bridge import RepoRegistryBridge


class RepoManager:
    """Обновление индексов, разрешение версий между несколькими источниками и безопасная загрузка .depkg."""

    def __init__(
        self,
        store: Optional[RepoConfigStore] = None,
        client: Optional[GitHubReleaseClient] = None,
        provider=None,
    ):
        self.store = store or RepoConfigStore(provider=provider)
        self.client = client or GitHubReleaseClient()

    def _repo_cache_dir(self, repo_name: str) -> str:
        return os.path.join(self.store.cache_dir, repo_name)

    def _index_cache_path(self, repo_name: str) -> str:
        return os.path.join(self._repo_cache_dir(repo_name), "index.json")

    def _meta_cache_path(self, repo_name: str) -> str:
        return os.path.join(self._repo_cache_dir(repo_name), "meta.json")

    def _archives_cache_dir(self, repo_name: str) -> str:
        return os.path.join(self._repo_cache_dir(repo_name), "archives")

    def _load_meta(self, repo_name: str) -> Dict[str, Any]:
        p = self._meta_cache_path(repo_name)
        if not os.path.isfile(p):
            return {}
        try:
            with open(p, "r", encoding="utf-8") as fh:
                return json.load(fh) or {}
        except Exception:
            return {}

    def _save_meta(self, repo_name: str, meta: Dict[str, Any]) -> None:
        os.makedirs(self._repo_cache_dir(repo_name), exist_ok=True)
        with open(self._meta_cache_path(repo_name), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2, ensure_ascii=False)

    def update_repo(self, repo: Dict[str, Any]) -> Dict[str, Any]:
        """Обновляет кэш index.json одного репозитория (с ETag для HTTP/GitHub)."""
        name = repo["name"]
        r_type = repo.get("type", "http")
        cache_idx = self._index_cache_path(name)
        os.makedirs(self._repo_cache_dir(name), exist_ok=True)

        if r_type == "local":
            src_path = repo.get("path") or ""
            idx_src = os.path.join(src_path, "index.json") if os.path.isdir(src_path) else src_path
            if not os.path.isfile(idx_src):
                raise DeployEngineError(f"Файл index.json не найден в локальном репозитории '{name}': {idx_src}")
            shutil.copy2(idx_src, cache_idx)
            data = self.load_cached_index(name) or {}
            return {"name": name, "status": "updated", "packages": len(data.get("packages", {}))}

        prev_meta = self._load_meta(name)
        etag = prev_meta.get("etag") if os.path.isfile(cache_idx) else None

        if r_type == "github":
            raw, new_etag, not_mod = self.client.fetch_github_asset(
                repo["repo"],
                repo.get("tag", "repo"),
                "index.json",
                token_env=repo.get("token_env"),
                etag=etag,
            )
        else:
            url = repo["url"]
            if not url.endswith(".json"):
                url = url.rstrip("/") + "/index.json"
            headers = {}
            tok = self.client.resolve_token(repo.get("token_env"), allow_git_fallback=False)
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
            raw, new_etag, not_mod = self.client.fetch_http_bytes(url, etag=etag, headers=headers)

        if not_mod:
            data = self.load_cached_index(name) or {}
            return {"name": name, "status": "not_modified", "packages": len(data.get("packages", {}))}

        try:
            parsed = json.loads((raw or b"{}").decode("utf-8"))
        except Exception as err:
            raise DeployEngineError(f"Некорректный JSON в index.json репозитория '{name}': {err}")
        if not isinstance(parsed, dict) or not isinstance(parsed.get("packages"), dict):
            raise DeployEngineError(f"Некорректная схема index.json в репозитории '{name}'.")

        tmp = f"{cache_idx}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(parsed, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, cache_idx)
        if new_etag:
            self._save_meta(name, {"etag": new_etag})
        return {"name": name, "status": "updated", "packages": len(parsed.get("packages", {}))}

    def update_all(self, log_fn=None) -> List[Dict[str, Any]]:
        """Обновляет все включённые репозитории из repos.json (ошибка одного не прерывает остальные)."""
        results: List[Dict[str, Any]] = []
        ok_count = 0
        errors: List[str] = []
        for repo in self.store.load_repos():
            if not repo.get("enabled", True):
                continue
            try:
                res = self.update_repo(repo)
                results.append(res)
                ok_count += 1
                if callable(log_fn):
                    st = "актуален (304)" if res["status"] == "not_modified" else "обновлён"
                    log_fn(f"🔄 Репозиторий '{res['name']}': {st} (пакетов: {res['packages']})")
            except DeployEngineError as err:
                err_msg = str(err)
                errors.append(f"{repo['name']}: {err_msg}")
                results.append({"name": repo["name"], "status": "error", "packages": 0, "error": err_msg})
                if callable(log_fn):
                    log_fn(f"❗ Репозиторий '{repo['name']}': ошибка обновления — {err_msg}")
        if errors and ok_count == 0:
            raise DeployEngineError(errors[0] if len(errors) == 1 else "; ".join(errors))
        return results

    def load_cached_index(self, repo_name: str) -> Optional[Dict[str, Any]]:
        idx_path = self._index_cache_path(repo_name)
        if not os.path.isfile(idx_path):
            return None
        try:
            with open(idx_path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    def collect_candidates(self) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        """Возвращает (best_by_name, by_repo_pkg) с разрешением по SemVer/priority и сохранением категорий."""
        best_by_name, by_repo_pkg, _ = RepoRegistryBridge.collect_candidates(
            self.store.load_repos(), self.load_cached_index
        )
        return best_by_name, by_repo_pkg

    def register_into_registry(self, registry) -> int:
        """Добавляет категории и пакеты репозиториев в PackageRegistry (поддерживая repo/pkg и category/pkg)."""
        return RepoRegistryBridge.register_into_registry(
            self.store.load_repos(), self.load_cached_index, registry
        )

    def _download_archive_bytes(self, repo: Dict[str, Any], entry: Dict[str, Any]) -> bytes:
        r_type = repo.get("type", "http")
        filename = entry.get("filename") or entry.get("asset_name") or "package.depkg"
        raw_url = str(entry.get("url") or filename)

        if r_type == "local":
            base_dir = repo.get("path") or ""
            base_dir = os.path.dirname(base_dir) if os.path.isfile(base_dir) else base_dir
            src_file = raw_url[len("file://") :] if raw_url.startswith("file://") else os.path.join(base_dir, raw_url)
            if not os.path.isfile(src_file):
                raise DeployEngineError(f"Локальный архив пакета не найден: {src_file}")
            with open(src_file, "rb") as fh:
                return fh.read()

        if r_type == "github":
            tag = entry.get("github_tag") or repo.get("tag", "repo")
            asset = entry.get("asset_name") or os.path.basename(raw_url)
            if raw_url.startswith(("https://", "http://")) and not self.client.resolve_token(repo.get("token_env")):
                try:
                    data, _, _ = self.client.fetch_http_bytes(raw_url)
                    return data or b""
                except DeployEngineError as err:
                    if not self.client.is_auth_or_not_found_error(err):
                        raise
                    data, _, _ = self.client.fetch_github_asset(
                        repo["repo"], tag, asset, token_env=repo.get("token_env"), force_git_fallback=True
                    )
                    return data or b""
            data, _, _ = self.client.fetch_github_asset(
                repo["repo"], tag, asset, token_env=repo.get("token_env")
            )
            return data or b""

        if raw_url.startswith(("https://", "http://")):
            full_url = raw_url
        else:
            base = repo["url"]
            if base.endswith(".json"):
                base = base.rsplit("/", 1)[0] + "/"
            elif not base.endswith("/"):
                base += "/"
            full_url = urllib.parse.urljoin(base, raw_url)
        headers = {}
        tok = self.client.resolve_token(repo.get("token_env"), allow_git_fallback=False)
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        data, _, _ = self.client.fetch_http_bytes(full_url, headers=headers)
        return data or b""

    def ensure_package_archive(self, pkg_data: Dict[str, Any], log_fn=None) -> str:
        """Гарантирует наличие проверенного по SHA-256 архива .depkg в локальном кэше и возвращает путь к нему."""
        if not pkg_data.get("is_remote_repo"):
            return str(pkg_data.get("archive_path") or "")

        repo = pkg_data["repo_config"]
        entry = pkg_data["repo_entry"]
        expected_sha = str(entry.get("sha256") or "").strip().lower()
        if not expected_sha:
            raise DeployEngineError(f"В индексе репозитория '{repo['name']}' отсутствует sha256 для пакета '{pkg_data['name']}'.")

        filename = os.path.basename(entry.get("filename") or f"{pkg_data['name']}-{pkg_data['version']}.depkg")
        cache_dir = self._archives_cache_dir(repo["name"])
        os.makedirs(cache_dir, exist_ok=True)
        dest_path = os.path.join(cache_dir, filename)

        if os.path.isfile(dest_path):
            if RepoIndexBuilder.compute_file_sha256(dest_path).lower() == expected_sha:
                return dest_path
            os.remove(dest_path)

        if callable(log_fn):
            log_fn(f"🌐 Загрузка пакета '{pkg_data['name']}' ({pkg_data['version']}) из репозитория '{repo['name']}'...")
        blob = self._download_archive_bytes(repo, entry)
        tmp_path = f"{dest_path}.tmp"
        with open(tmp_path, "wb") as fh:
            fh.write(blob)

        actual_sha = RepoIndexBuilder.compute_file_sha256(tmp_path).lower()
        if actual_sha != expected_sha:
            os.remove(tmp_path)
            raise DeployEngineError(
                f"Нарушение целостности (SHA-256) архива '{filename}': "
                f"ожидалось {expected_sha[:16]}..., получено {actual_sha[:16]}..."
            )
        os.replace(tmp_path, dest_path)
        return dest_path
