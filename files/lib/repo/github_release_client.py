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


class GitHubReleaseClient:
    """Клиент загрузки index.json и ассетов .depkg из HTTP-источников и GitHub Releases."""

    USER_AGENT = "deploy-engine/4.1.0"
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

    @staticmethod
    def resolve_token(token_env: Optional[str]) -> Optional[str]:
        if not token_env:
            return None
        val = (os.environ.get(str(token_env)) or "").strip()
        return val or None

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
        url = f"{self.api_base}/repos/{repo_slug}/releases/tags/{urllib.parse.quote(tag, safe='')}"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
        }
        raw, new_etag, not_mod = self.fetch_http_bytes(url, etag=etag, headers=headers)
        if not_mod or raw is None:
            return None, new_etag, True
        try:
            return json.loads(raw.decode("utf-8")), new_etag, False
        except Exception as err:
            raise DeployEngineError(f"Некорректный JSON ответа GitHub API для {repo_slug}@{tag}: {err}")

    def fetch_github_asset(
        self,
        repo_slug: str,
        tag: str,
        asset_name: str,
        token_env: Optional[str] = None,
        etag: Optional[str] = None,
    ) -> Tuple[Optional[bytes], Optional[str], bool]:
        """
        Скачивает файл ассета (index.json или *.depkg) из GitHub Release.
        - Если задан токен в ENV -> работает через GitHub Releases API (приватные и публичные репозитории).
        - Если токена нет -> скачивает по прямому публичному URL с ETag (без расхода лимита API).
        """
        token = self.resolve_token(token_env)
        if token:
            release_meta, new_etag, not_mod = self._fetch_github_release_meta(repo_slug, tag, token, etag=etag)
            if not_mod:
                return None, new_etag, True
            assets = (release_meta or {}).get("assets") or []
            matched = next((a for a in assets if a.get("name") == asset_name), None)
            if not matched:
                raise DeployEngineError(
                    f"Ассет '{asset_name}' не найден в GitHub Release '{repo_slug}@{tag}'."
                )
            asset_url = matched.get("url") or f"{self.api_base}/repos/{repo_slug}/releases/assets/{matched.get('id')}"
            data, _, _ = self.fetch_http_bytes(
                asset_url,
                headers={
                    "Accept": "application/octet-stream",
                    "Authorization": f"Bearer {token}",
                },
            )
            return data, new_etag, False

        direct_url = f"{self.web_base}/{repo_slug}/releases/download/{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(asset_name, safe='')}"
        return self.fetch_http_bytes(direct_url, etag=etag)
