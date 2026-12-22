"""
HTTP / GitHub Releases клиент (на базе stdlib urllib.request) с поддержкой:
- приватных репозиториев GitHub через Releases API и Authorization: Bearer <ENV>;
- публичных репозиториев через прямые URL релизов и кэширование ETag / If-None-Match (304);
- способов публикации А (один тег repo) и Б (тег на каждую версию пакета).
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Tuple

from lib.core.deploy_engine_error import DeployEngineError
from lib.repo.git_credential_resolver import GitCredentialResolver


class GitHubReleaseClient:
    """Клиент загрузки index.json и ассетов .depkg из HTTP-источников и GitHub Releases."""

    USER_AGENT = "deploy-engine/4.5.0"
    TIMEOUT_SEC = 30

    def __init__(
        self,
        api_base: Optional[str] = None,
        web_base: Optional[str] = None,
        opener=None,
    ):
        self.api_base = (api_base or os.environ.get("DE_GITHUB_API_BASE") or "https://api.github.com").rstrip("/")
        self.web_base = (web_base or os.environ.get("DE_GITHUB_WEB_BASE") or "https://github.com").rstrip("/")
        self._opener = opener
        self._git_token_cache: Dict[str, Optional[str]] = {}

    @staticmethod
    def validate_remote_url(url: str) -> None:
        """Разрешает HTTPS (а также HTTP только для localhost / 127.0.0.1 / ::1 в тестах и локальных зеркалах)."""
        parsed = urllib.parse.urlparse(url)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
        if scheme == "https":
            return
        if scheme == "http" and host in ("localhost", "127.0.0.1", "::1"):
            return
        raise DeployEngineError(
            f"Небезопасный URL источника '{url}': для удалённых репозиториев требуется HTTPS."
        )

    def _web_host(self) -> str:
        return (urllib.parse.urlparse(self.web_base).hostname or "github.com").lower()

    def _get_cached_git_token(self, host: Optional[str] = None) -> Optional[str]:
        target_host = (host or self._web_host()).lower()
        if target_host not in self._git_token_cache:
            self._git_token_cache[target_host] = GitCredentialResolver.fill_from_git(host=target_host)
        return self._git_token_cache[target_host]

    def resolve_token(self, token_env: Optional[str], allow_git_fallback: bool = True) -> Optional[str]:
        """Возвращает токен из ENV (`token_env`), либо при его отсутствии — из `git credential fill`."""
        if not token_env:
            return None
        val = (os.environ.get(str(token_env)) or "").strip()
        if val:
            return val
        if allow_git_fallback:
            return self._get_cached_git_token()
        return None

    @staticmethod
    def is_auth_or_not_found_error(err: Exception) -> bool:
        """Возвращает True для HTTP 401/403/404 (типичный ответ GitHub на анонимный запрос к приватному репо)."""
        msg = str(err)
        return any(code in msg for code in ("HTTP 404", "HTTP 401", "HTTP 403"))

    def _open_request(self, req: urllib.request.Request):
        if self._opener is not None:
            return self._opener(req, timeout=self.TIMEOUT_SEC)
        return urllib.request.urlopen(req, timeout=self.TIMEOUT_SEC)

    def fetch_http_bytes(
        self,
        url: str,
        etag: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[Optional[bytes], Optional[str], bool]:
        """
        Выполняет HTTP GET запрос.
        Возвращает (bytes_or_None, new_etag, not_modified).
        """
        self.validate_remote_url(url)
        req_headers = {"User-Agent": self.USER_AGENT}
        if headers:
            req_headers.update(headers)
        if etag:
            req_headers["If-None-Match"] = etag

        req = urllib.request.Request(url, headers=req_headers, method="GET")
        try:
            with self._open_request(req) as resp:
                data = resp.read()
                resp_headers = getattr(resp, "headers", {}) or {}
                new_etag = resp_headers.get("ETag") or resp_headers.get("etag")
                return data, new_etag, False
        except urllib.error.HTTPError as err:
            if err.code == 304:
                return None, etag, True
            raise DeployEngineError(f"Ошибка HTTP {err.code} при обращении к '{url}': {err.reason}")
        except urllib.error.URLError as err:
            raise DeployEngineError(f"Сетевая ошибка при обращении к '{url}': {err.reason}")

    def _fetch_github_release_meta(self, repo_slug: str, tag: str, token: str, etag: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str], bool]:
        is_latest = str(tag or "").strip().lower() == "latest"
        if is_latest:
            url = f"{self.api_base}/repos/{repo_slug}/releases/latest"
        else:
            url = f"{self.api_base}/repos/{repo_slug}/releases/tags/{urllib.parse.quote(tag, safe='')}"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
        }
        try:
            raw, new_etag, not_mod = self.fetch_http_bytes(url, etag=etag, headers=headers)
        except DeployEngineError as err:
            if is_latest and "HTTP 404" in str(err):
                raise DeployEngineError(
                    f"Ошибка HTTP 404: стабильный релиз 'latest' не найден в '{repo_slug}' "
                    f"(убедитесь, что опубликован не-prerelease релиз с флагом Latest)."
                )
            raise
        if not_mod or raw is None:
            return None, new_etag, True
        try:
            return json.loads(raw.decode("utf-8")), new_etag, False
        except Exception as err:
            raise DeployEngineError(f"Некорректный JSON ответа GitHub API для {repo_slug}@{tag}: {err}")

    def _fetch_github_asset_via_api(
        self,
        repo_slug: str,
        tag: str,
        asset_name: str,
        token: str,
        etag: Optional[str] = None,
    ) -> Tuple[Optional[bytes], Optional[str], bool]:
        release_meta, new_etag, not_mod = self._fetch_github_release_meta(repo_slug, tag, token, etag=etag)
        if not_mod:
            return None, new_etag, True
        assets = (release_meta or {}).get("assets") or []
        matched = next((a for a in assets if a.get("name") == asset_name), None)
        if not matched:
            raise DeployEngineError(f"Ассет '{asset_name}' не найден в GitHub Release '{repo_slug}@{tag}'.")
        asset_url = matched.get("url") or f"{self.api_base}/repos/{repo_slug}/releases/assets/{matched.get('id')}"
        data, _, _ = self.fetch_http_bytes(
            asset_url,
            headers={
                "Accept": "application/octet-stream",
                "Authorization": f"Bearer {token}",
            },
        )
        return data, new_etag, False

    def fetch_github_asset(
        self,
        repo_slug: str,
        tag: str,
        asset_name: str,
        token_env: Optional[str] = None,
        etag: Optional[str] = None,
        force_git_fallback: bool = False,
    ) -> Tuple[Optional[bytes], Optional[str], bool]:
        """
        Скачивает файл ассета (index.json или *.depkg) из GitHub Release.
        - Если задан token_env -> читает ENV или автоматически подхватывает токен из `git credential fill`.
        - Если token_env не задан -> сначала пробует прямой публичный URL с ETag; при HTTP 401/403/404
          (приватный репозиторий) однократно повторяет запрос через GitHub API с токеном из `git credential fill`.
        """
        token = self.resolve_token(token_env) if token_env else (self._get_cached_git_token() if force_git_fallback else None)
        if token:
            return self._fetch_github_asset_via_api(repo_slug, tag, asset_name, token, etag=etag)

        if str(tag or "").strip().lower() == "latest":
            direct_url = f"{self.web_base}/{repo_slug}/releases/latest/download/{urllib.parse.quote(asset_name, safe='')}"
        else:
            direct_url = f"{self.web_base}/{repo_slug}/releases/download/{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(asset_name, safe='')}"
        try:
            return self.fetch_http_bytes(direct_url, etag=etag)
        except DeployEngineError as err:
            if not self.is_auth_or_not_found_error(err):
                raise
            fallback_token = self._get_cached_git_token()
            if not fallback_token:
                raise
            return self._fetch_github_asset_via_api(repo_slug, tag, asset_name, fallback_token, etag=etag)
