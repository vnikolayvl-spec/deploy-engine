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
from lib.core.version_utils import parse_semver
from lib.repo.github_release_client import GitHubReleaseClient
from lib.repo.repo_config_store import RepoConfigStore
from lib.repo.repo_index_builder import RepoIndexBuilder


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
            tok = self.client.resolve_token(repo.get("token_env"))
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
        """Обновляет все включённые репозитории из repos.json."""
        results: List[Dict[str, Any]] = []
        for repo in self.store.load_repos():
            if not repo.get("enabled", True):
                continue
            res = self.update_repo(repo)
            results.append(res)
            if callable(log_fn):
                st = "актуален (304)" if res["status"] == "not_modified" else "обновлён"
                log_fn(f"🔄 Репозиторий '{res['name']}': {st} (пакетов: {res['packages']})")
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
        """
        Возвращает:
        - best_by_name: лучший кандидат для короткого имени пакета (макс. SemVer, при равенстве — макс. priority);
        - by_repo_pkg: все кандидаты под явным ключом '<repo>/<pkg>'.
        """
        best_by_name: Dict[str, Tuple[Tuple, int, Dict[str, Any]]] = {}
        by_repo_pkg: Dict[str, Dict[str, Any]] = {}

        for repo in self.store.load_repos():
            if not repo.get("enabled", True):
                continue
            r_name = repo["name"]
            prio = int(repo.get("priority", 100))
            idx_data = self.load_cached_index(r_name)
            if not idx_data:
                continue
            for pkg_name, entries in (idx_data.get("packages") or {}).items():
                if not isinstance(entries, list) or not entries:
                    continue
                sorted_entries = sorted(entries, key=lambda e: parse_semver(e.get("version", "0.0.0")), reverse=True)
                top = dict(sorted_entries[0])
                ver_tuple = parse_semver(top.get("version", "0.0.0"))
                pkg_meta = {
                    "type": "package",
                    "name": pkg_name,
                    "version": str(top.get("version", "1.0.0")),
                    "min_engine_version": str(top.get("min_engine_version") or ""),
                    "desc": str(top.get("summary") or ""),
                    "description": str(top.get("summary") or ""),
                    "platforms": list(top.get("platforms") or []),
                    "requires": list(top.get("requires") or []),
                    "units": {},
                    "active": True,
                    "is_remote_repo": True,
                    "is_archive": True,
                    "repo_name": r_name,
                    "repo_config": dict(repo),
                    "repo_entry": top,
                    "source_type": f"repo:{r_name}",
                    "folder_path": f"repo/{r_name}",
                }
                by_repo_pkg[f"{r_name}/{pkg_name}"] = pkg_meta
                prev = best_by_name.get(pkg_name)
                if prev is None or (ver_tuple, prio) > (prev[0], prev[1]):
                    best_by_name[pkg_name] = (ver_tuple, prio, pkg_meta)

        return {k: v[2] for k, v in best_by_name.items()}, by_repo_pkg

    def register_into_registry(self, registry) -> int:
        """Добавляет кэшированные пакеты репозиториев в PackageRegistry (поддерживая repo/pkg и разрешение по SemVer)."""
        best_by_name, by_repo_pkg = self.collect_candidates()
        added = 0
        for full_key, pkg_meta in by_repo_pkg.items():
            repo_name = pkg_meta["repo_name"]
            pkg_name = pkg_meta["name"]
            if full_key in registry.packages:
                continue
            is_best = best_by_name.get(pkg_name, {}).get("repo_name") == repo_name
            existing_local = registry.get(pkg_name) if registry.has(pkg_name) else None
            local_newer_or_eq = bool(
                existing_local
                and not existing_local.get("is_remote_repo")
                and parse_semver(existing_local.get("version", "0.0.0")) >= parse_semver(pkg_meta["version"])
            )
            if not is_best or local_newer_or_eq:
                registry.packages[full_key] = pkg_meta
                registry.resolver.register_package(full_key, full_key, aliases=[])
            else:
                registry.register(pkg_meta, full_key, aliases=[pkg_name])
            added += 1
        return added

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
                data, _, _ = self.client.fetch_http_bytes(raw_url)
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
        tok = self.client.resolve_token(repo.get("token_env"))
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
