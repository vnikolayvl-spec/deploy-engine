"""
Хранилище конфигурации репозиториев (repos.json) и путей кэширования индексов/архивов.
Токены доступа никогда не сохраняются в repos.json — хранится только имя переменной ENV (token_env).
"""
import json
import os
import re
from typing import Any, Dict, List, Optional

from lib.config import ENGINE_DATA_DIR
from lib.core.deploy_engine_error import DeployEngineError


class RepoConfigStore:
    """Управляет списком подключённых репозиториев в repos.json и каталогом кэша репозиториев."""

    ENV_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

    def __init__(self, repos_file: Optional[str] = None, cache_dir: Optional[str] = None, provider=None):
        self.provider = provider
        self.repos_file = repos_file or self._resolve_repos_file()
        self.cache_dir = cache_dir or self._resolve_cache_dir()

    def _resolve_repos_file(self) -> str:
        env_override = (os.environ.get("DE_REPOS_FILE") or "").strip()
        if env_override:
            return os.path.abspath(env_override)
        if self.provider and getattr(self.provider, "is_sandbox", False):
            env_base = self.provider.get_paths()["env_path"]
            return os.path.join(env_base, "de_deploy-engine", "repos.json")
        return os.path.join(ENGINE_DATA_DIR, "repos.json")

    def _resolve_cache_dir(self) -> str:
        env_override = (os.environ.get("DE_REPOS_CACHE_DIR") or "").strip()
        if env_override:
            return os.path.abspath(env_override)
        if self.provider and getattr(self.provider, "is_sandbox", False):
            sb_root = getattr(self.provider, "sandbox_dir", None) or os.path.dirname(self.provider.get_paths()["state_dir"])
            return os.path.join(sb_root, "var", "cache", "de_deploy-engine", "repos")
        sys_cache = "/var/cache/de_deploy-engine/repos"
        if os.path.isdir("/var/cache") and os.access("/var/cache", os.W_OK):
            return sys_cache
        return os.path.join(ENGINE_DATA_DIR, "cache", "repos")

    @classmethod
    def validate_token_env(cls, token_env: Optional[str]) -> Optional[str]:
        """Проверяет, что передано имя переменной ENV, а не сам токен."""
        if not token_env:
            return None
        clean = str(token_env).strip()
        if not clean:
            return None
        if clean.startswith(("ghp_", "github_pat_", "gho_", "ghu_", "ghs_")) or not cls.ENV_VAR_RE.match(clean):
            raise DeployEngineError(
                f"Некорректное значение --token-env '{clean}'. "
                "Укажите имя переменной окружения (например, DE_GITHUB_TOKEN), а не сам секретный токен."
            )
        return clean

    @classmethod
    def parse_source_spec(cls, url_or_spec: str, tag: str = "repo") -> Dict[str, Any]:
        """Определяет тип источника (github / http / local) по строке URL или спецификации."""
        raw = (url_or_spec or "").strip()
        if not raw:
            raise DeployEngineError("Не указан URL или источник репозитория.")
        if raw.startswith("github:"):
            slug = raw[len("github:") :].strip().strip("/")
            parts = slug.split("/")
            if len(parts) != 2 or not all(parts):
                raise DeployEngineError(f"Некорректный формат GitHub репозитория: '{raw}' (ожидается github:owner/repo).")
            return {"type": "github", "repo": slug, "tag": (tag or "repo").strip(), "url": raw}
        if raw.startswith(("https://", "http://")):
            return {"type": "http", "url": raw}
        if raw.startswith("file://"):
            local_p = os.path.abspath(raw[len("file://") :])
            return {"type": "local", "path": local_p, "url": raw}
        abs_p = os.path.abspath(raw)
        return {"type": "local", "path": abs_p, "url": f"file://{abs_p}"}

    def load_repos(self) -> List[Dict[str, Any]]:
        """Загружает список репозиториев из repos.json."""
        if not os.path.isfile(self.repos_file):
            return []
        try:
            with open(self.repos_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            repos = data.get("repos", []) if isinstance(data, dict) else []
            return [r for r in repos if isinstance(r, dict) and r.get("name")]
        except Exception:
            return []

    def save_repos(self, repos: List[Dict[str, Any]]) -> None:
        """Атомарно сохраняет repos.json."""
        os.makedirs(os.path.dirname(os.path.abspath(self.repos_file)), exist_ok=True)
        payload = {"schema_version": 1, "repos": repos}
        tmp = f"{self.repos_file}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, self.repos_file)

    def add_repo(
        self,
        name: str,
        url_or_spec: str,
        priority: int = 100,
        tag: str = "repo",
        token_env: Optional[str] = None,
        enabled: bool = True,
    ) -> Dict[str, Any]:
        """Добавляет или обновляет источник репозитория в repos.json."""
        clean_name = (name or "").strip()
        if not clean_name or not self.NAME_RE.match(clean_name):
            raise DeployEngineError(f"Некорректное имя репозитория: '{name}' (допустимы латиница, цифры, '-', '_', '.').")
        safe_token_env = self.validate_token_env(token_env)
        spec = self.parse_source_spec(url_or_spec, tag=tag)

        entry: Dict[str, Any] = {
            "name": clean_name,
            "priority": int(priority),
            "enabled": bool(enabled),
            **spec,
        }
        if safe_token_env:
            entry["token_env"] = safe_token_env

        repos = [r for r in self.load_repos() if r.get("name") != clean_name]
        repos.append(entry)
        repos.sort(key=lambda r: (-int(r.get("priority", 100)), str(r.get("name", ""))))
        self.save_repos(repos)
        return entry

    def remove_repo(self, name: str) -> bool:
        """Удаляет репозиторий из repos.json по имени."""
        clean_name = (name or "").strip()
        repos = self.load_repos()
        filtered = [r for r in repos if r.get("name") != clean_name]
        if len(filtered) == len(repos):
            return False
        self.save_repos(filtered)
        return True

    def get_repo(self, name: str) -> Optional[Dict[str, Any]]:
        for repo in self.load_repos():
            if repo.get("name") == name:
                return repo
        return None
