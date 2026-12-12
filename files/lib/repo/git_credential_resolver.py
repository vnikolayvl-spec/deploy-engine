"""
Безопасное неинтерактивное получение GitHub-токена из системного git credential helper:
- на серверах под root/обычным пользователем читает ~/.git-credentials (credential.helper = store);
- на macOS/Linux под sudo при отсутствии кредов у root выполняет запрос от имени SUDO_USER
  со сбросом привилегий (user=uid, group=gid, HOME пользователя) для доступа к osxkeychain / ~/.git-credentials;
- всегда задаёт GIT_TERMINAL_PROMPT=0 и таймаут 5 с, никогда не блокирует stdin и не логирует токен.
"""
import os
import pwd
import shutil
import subprocess
from typing import Dict, Optional


class GitCredentialResolver:
    """Извлекает HTTPS-токен для хоста (по умолчанию github.com) из ENV или `git credential fill`."""

    TIMEOUT_SEC = 5

    @staticmethod
    def is_git_fallback_disabled() -> bool:
        val = (os.environ.get("DE_DISABLE_GIT_CREDENTIAL") or "").strip().lower()
        return val in ("1", "true", "yes", "on")

    @staticmethod
    def _parse_password(stdout: str) -> Optional[str]:
        for raw_line in (stdout or "").splitlines():
            line = raw_line.strip()
            if line.startswith("password="):
                secret = line.split("=", 1)[1].strip()
                if secret:
                    return secret
        return None

    @classmethod
    def _run_fill(cls, git_bin: str, host: str, user_info: Optional[Dict[str, object]] = None) -> Optional[str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "never"

        kwargs: Dict[str, object] = {
            "input": f"protocol=https\nhost={host}\n\n",
            "capture_output": True,
            "text": True,
            "timeout": cls.TIMEOUT_SEC,
            "check": False,
        }
        if user_info is not None:
            env["HOME"] = str(user_info["home"])
            env["USER"] = str(user_info["user"])
            env["LOGNAME"] = str(user_info["user"])
            if os.geteuid() == 0 and int(user_info["uid"]) != 0:
                kwargs["user"] = int(user_info["uid"])
                kwargs["group"] = int(user_info["gid"])
        kwargs["env"] = env

        try:
            proc = subprocess.run([git_bin, "credential", "fill"], **kwargs)
        except Exception:
            return None
        if proc.returncode != 0:
            return None
        return cls._parse_password(proc.stdout)

    @staticmethod
    def _resolve_sudo_user_info() -> Optional[Dict[str, object]]:
        if os.geteuid() != 0:
            return None
        sudo_user = (os.environ.get("SUDO_USER") or "").strip()
        if not sudo_user or sudo_user == "root":
            return None
        try:
            pw = pwd.getpwnam(sudo_user)
        except KeyError:
            return None
        return {"user": pw.pw_name, "uid": pw.pw_uid, "gid": pw.pw_gid, "home": pw.pw_dir}

    @classmethod
    def fill_from_git(cls, host: str = "github.com") -> Optional[str]:
        """Возвращает HTTPS-пароль/токен из `git credential fill` (с fallback на SUDO_USER при sudo)."""
        if cls.is_git_fallback_disabled():
            return None
        clean_host = (host or "github.com").strip().lower()
        if not clean_host:
            return None
        git_bin = shutil.which("git")
        if not git_bin:
            return None

        token = cls._run_fill(git_bin, clean_host, user_info=None)
        if token:
            return token

        sudo_info = cls._resolve_sudo_user_info()
        if sudo_info is not None:
            return cls._run_fill(git_bin, clean_host, user_info=sudo_info)
        return None

    @classmethod
    def resolve_token(
        cls,
        token_env: Optional[str] = None,
        host: str = "github.com",
        allow_git_fallback: bool = True,
    ) -> Optional[str]:
        """Приоритет: явная переменная ENV (`token_env`) -> `git credential fill` для `host`."""
        if token_env:
            val = (os.environ.get(str(token_env)) or "").strip()
            if val:
                return val
        if allow_git_fallback:
            return cls.fill_from_git(host=host)
        return None
