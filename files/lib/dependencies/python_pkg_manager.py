"""
Менеджер виртуальных окружений Python (общий venv Deploy Engine + опция isolated для пакета)
и установки pip-зависимостей без конфликта с PEP 668 (externally-managed-environment).
"""
import os
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

from lib.config import IS_DEPLOY_ENGINE_ENV, VENV_PATH
from lib.core.deploy_engine_error import DeployEngineError
from lib.core.execution_context import ExecutionContext


class PythonPackageManager:
    """Управление общим и изолированными Python venv и установкой зависимостей через venv pip."""

    def __init__(
        self,
        venv_path: Optional[str] = None,
        context: Optional[ExecutionContext] = None,
        provider=None,
    ):
        self._explicit_venv_path = venv_path
        self.context = context or ExecutionContext()
        self.provider = provider

    @property
    def venv_path(self) -> str:
        """Возвращает актуальный путь общего виртуального окружения Deploy Engine."""
        return self.get_shared_venv_path()

    @venv_path.setter
    def venv_path(self, value: Optional[str]) -> None:
        self._explicit_venv_path = value

    @staticmethod
    def normalize_venv_spec(raw_spec: Any, has_python_packages: bool = False) -> Dict[str, Any]:
        """Нормализует поле venv из manifest.json: shared (по умолчанию) или isolated."""
        mode = "shared"
        system_site = False
        enabled = bool(has_python_packages)

        if isinstance(raw_spec, bool):
            enabled = raw_spec or enabled
        elif isinstance(raw_spec, str):
            tok = raw_spec.strip().lower()
            if tok in ("isolated", "package", "private", "per-package"):
                mode = "isolated"
                enabled = True
            elif tok in ("shared", "global", "engine", "true", "yes", "1"):
                mode = "shared"
                enabled = True
            elif tok in ("none", "false", "no", "0", "off"):
                enabled = bool(has_python_packages)
        elif isinstance(raw_spec, dict):
            raw_mode = str(raw_spec.get("mode") or raw_spec.get("type") or "shared").strip().lower()
            if raw_mode in ("isolated", "package", "private", "per-package"):
                mode = "isolated"
            system_site = bool(raw_spec.get("system_site_packages", False))
            raw_enabled = raw_spec.get("enabled")
            enabled = bool(has_python_packages) if raw_enabled is None else (bool(raw_enabled) or bool(has_python_packages))

        return {"mode": mode, "system_site_packages": system_site, "enabled": enabled}

    def get_shared_venv_path(self) -> str:
        """Вычисляет путь общего venv с учётом песочницы, провайдера ОС и DE_VENV_PATH."""
        if self._explicit_venv_path:
            return os.path.abspath(self._explicit_venv_path)
        if self.provider and getattr(self.provider, "is_sandbox", False):
            opt_dir = self.provider.get_paths().get("opt_dir", "/opt")
            return os.path.join(opt_dir, "de_deploy-engine", "venv")
        env_override = (os.environ.get("DE_VENV_PATH") or "").strip()
        if env_override and env_override != "#AUTO#":
            return os.path.abspath(env_override)
        if self.provider and IS_DEPLOY_ENGINE_ENV:
            opt_dir = self.provider.get_paths().get("opt_dir", "/opt")
            return os.path.join(opt_dir, "de_deploy-engine", "venv")
        return os.path.abspath(VENV_PATH)

    def get_isolated_venv_path(self, pkg_name: str) -> str:
        """Возвращает путь изолированного venv пакета: <OPT_DIR>/de_<pkg>/venv."""
        opt_dir = self.provider.get_paths().get("opt_dir", "/opt") if self.provider else "/opt"
        return os.path.join(opt_dir, f"de_{pkg_name}", "venv")

    @staticmethod
    def get_venv_python(venv_dir: str) -> str:
        """Возвращает путь к интерпретатору python3/python внутри указанного venv."""
        py3 = os.path.join(venv_dir, "bin", "python3")
        py = os.path.join(venv_dir, "bin", "python")
        if os.path.exists(py3):
            return py3
        if os.path.exists(py):
            return py
        return py3

    def resolve_package_venv(
        self, pkg_name: str, pkg_spec: Optional[Dict[str, Any]] = None
    ) -> Tuple[str, str, bool]:
        """
        Возвращает кортеж (pkg_venv_dir, pkg_python_bin, is_isolated) для подстановки макросов и установки.
        Если venv не запрошен и физически отсутствует — pkg_python_bin указывает на системный python3.
        """
        spec = pkg_spec or {}
        norm = self.normalize_venv_spec(spec.get("venv"), has_python_packages=bool(spec.get("python_packages")))
        is_isolated = norm["mode"] == "isolated"
        venv_dir = self.get_isolated_venv_path(pkg_name) if is_isolated else self.get_shared_venv_path()

        venv_py = self.get_venv_python(venv_dir)
        if norm["enabled"] or os.path.exists(venv_py):
            return venv_dir, venv_py, is_isolated

        sys_py = shutil.which("python3") or sys.executable or "python3"
        return venv_dir, sys_py, is_isolated

    def get_pip_binary(self, venv_dir: Optional[str] = None) -> str:
        """Возвращает путь к pip внутри указанного или общего venv (с fallback на системный pip3)."""
        target = venv_dir or self.get_shared_venv_path()
        if target:
            venv_pip = os.path.join(target, "bin", "pip")
            if os.path.exists(venv_pip):
                return venv_pip
        return shutil.which("pip3") or shutil.which("pip") or "pip3"

    @staticmethod
    def _is_venv_healthy(venv_dir: str) -> bool:
        """Проверяет, что venv существует и в нём доступен модуль pip."""
        py_bin = PythonPackageManager.get_venv_python(venv_dir)
        if not os.path.isfile(py_bin):
            return False
        try:
            proc = subprocess.run(
                [py_bin, "-m", "pip", "--version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
            return proc.returncode == 0
        except Exception:
            return False

    def ensure_venv(self, venv_dir: str, system_site_packages: bool = False) -> str:
        """Гарантирует наличие рабочего venv по пути venv_dir и возвращает путь к его python3."""
        py_bin = self.get_venv_python(venv_dir)
        if self.context.dry_run:
            self.context.log(f"🔎 [DRY-RUN] Проверка/создание Python venv: {venv_dir}")
            return py_bin

        if self._is_venv_healthy(venv_dir):
            return self.get_venv_python(venv_dir)

        parent_dir = os.path.dirname(venv_dir)
        if parent_dir and not os.path.exists(parent_dir):
            os.makedirs(parent_dir, mode=0o755, exist_ok=True)

        if os.path.exists(venv_dir):
            self.context.log(f"🔄 Пересоздание повреждённого Python venv: {venv_dir}")
            shutil.rmtree(venv_dir, ignore_errors=True)
        else:
            self.context.log(f"📦 Создание Python venv: {venv_dir}")

        base_python = shutil.which("python3") or sys.executable or "python3"
        cmd = [base_python, "-m", "venv"]
        if system_site_packages:
            cmd.append("--system-site-packages")
        cmd.append(venv_dir)

        try:
            self.context.run_logged_subprocess(cmd)
        except subprocess.CalledProcessError as err:
            raise DeployEngineError(
                f"Не удалось создать Python venv '{venv_dir}' (установите пакет python3-venv): {err}"
            )

        py_bin = self.get_venv_python(venv_dir)
        if not self._is_venv_healthy(venv_dir):
            try:
                self.context.run_logged_subprocess([py_bin, "-m", "ensurepip", "--upgrade"])
            except subprocess.CalledProcessError as err:
                raise DeployEngineError(f"В созданном venv '{venv_dir}' недоступен pip: {err}")

        return self.get_venv_python(venv_dir)

    def install(
        self,
        packages: List[str],
        base_dir: Optional[str] = None,
        pkg_name: Optional[str] = None,
        venv_spec: Optional[Any] = None,
    ) -> Optional[str]:
        """
        Создаёт venv (общий или isolated) при необходимости и устанавливает Python-зависимости
        строго через <venv>/bin/python -m pip install (без конфликта с PEP 668).
        Возвращает путь venv (или None, если окружение не требовалось).
        """
        norm = self.normalize_venv_spec(venv_spec, has_python_packages=bool(packages))
        if not norm["enabled"]:
            return None

        if norm["mode"] == "isolated" and pkg_name:
            target_venv = self.get_isolated_venv_path(pkg_name)
        else:
            target_venv = self.get_shared_venv_path()

        if self.provider and getattr(self.provider, "is_sandbox", False) and not packages and self.context.dry_run:
            self.context.log(f"🔎 [DRY-RUN] Создание venv: {target_venv}")
            return target_venv

        py_bin = self.ensure_venv(target_venv, system_site_packages=norm["system_site_packages"])

        for item in packages or []:
            if item.endswith(".txt"):
                req_path = os.path.join(base_dir, item) if base_dir else item
                if self.context.dry_run:
                    self.context.log(f"🔎 [DRY-RUN] Установка Python requirements в {target_venv}: {req_path}")
                    continue
                if self.provider and getattr(self.provider, "is_sandbox", False):
                    self.context.log(f"🔒 [SANDBOX] Имитация pip install -r {req_path} в {target_venv}")
                    continue
                self.context.log(f"🐍 Установка Python зависимостей из {req_path} ({target_venv})...")
                cmd = [py_bin, "-m", "pip", "install", "-r", req_path]
            else:
                if self.context.dry_run:
                    self.context.log(f"🔎 [DRY-RUN] Установка Python пакета в {target_venv}: {item}")
                    continue
                if self.provider and getattr(self.provider, "is_sandbox", False):
                    self.context.log(f"🔒 [SANDBOX] Имитация pip install {item} в {target_venv}")
                    continue
                self.context.log(f"🐍 Установка Python пакета {item} ({target_venv})...")
                cmd = [py_bin, "-m", "pip", "install", item]

            try:
                self.context.run_logged_subprocess(cmd)
            except subprocess.CalledProcessError as err:
                raise DeployEngineError(f"Ошибка при установке Python зависимости '{item}': {err}")

        return target_venv
