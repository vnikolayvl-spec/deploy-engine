"""
Hook context and macro substitution engine with EnvironmentProvider path and venv support.
"""
import os
import shutil
import sys
from typing import Dict, Optional
from lib.config import (
    DATA_PREFIX,
    ENV_PATH,
    ENV_PREFIX,
    OPT_DIR,
    STATE_DIR,
    SYS_BIN,
    SYS_SYSTEMD,
    VENV_PATH,
)
from lib.providers.base_provider import BaseEnvironmentProvider


class HookContext:
    """Подстановка системных макросов в команды хуков и подписок с учётом провайдера ОС и venv."""

    def __init__(
        self,
        pkg_name: str,
        pkg_dir: str = ".",
        provider: Optional[BaseEnvironmentProvider] = None,
        extra_macros: Optional[Dict[str, str]] = None,
    ):
        self.pkg_name = pkg_name
        self.pkg_dir = os.path.abspath(pkg_dir)
        self.provider = provider
        self.extra_macros = dict(extra_macros or {})

    def _resolve_venv_macros(self, opt_dir: str) -> Dict[str, str]:
        if self.provider and getattr(self.provider, "is_sandbox", False):
            shared_venv = os.path.join(opt_dir, "de_deploy-engine", "venv")
        else:
            shared_venv = VENV_PATH
        iso_venv = os.path.join(opt_dir, f"de_{self.pkg_name}", "venv")
        pkg_venv = iso_venv if os.path.isdir(iso_venv) else shared_venv
        py3 = os.path.join(pkg_venv, "bin", "python3")
        py = os.path.join(pkg_venv, "bin", "python")
        if os.path.exists(py3):
            pkg_python = py3
        elif os.path.exists(py):
            pkg_python = py
        else:
            pkg_python = shutil.which("python3") or sys.executable or "python3"
        return {
            "{{VENV_PATH}}": shared_venv,
            "{{PKG_VENV}}": pkg_venv,
            "{{PKG_PYTHON}}": pkg_python,
        }

    def get_macros(self) -> Dict[str, str]:
        """Возвращает словарь системных переменных для интерполяции."""
        paths = (
            self.provider.get_paths()
            if self.provider
            else {
                "sys_bin": SYS_BIN,
                "sys_systemd": SYS_SYSTEMD,
                "env_path": ENV_PATH,
                "state_dir": STATE_DIR,
                "opt_dir": OPT_DIR,
            }
        )
        env_base = paths["env_path"]
        state_base = paths["state_dir"]
        opt_base = paths.get("opt_dir", OPT_DIR)
        macros = {
            "{{SYS_BIN}}": paths["sys_bin"],
            "{{SYS_SYSTEMD}}": paths["sys_systemd"],
            "{{ENV_PATH}}": env_base,
            "{{STATE_DIR}}": state_base,
            "{{OPT_DIR}}": opt_base,
            "{{PKG_NAME}}": self.pkg_name,
            "{{PKG_DIR}}": self.pkg_dir,
            "{{BASE_DIR}}": self.pkg_dir,
            "{{ROOT_DIR}}": os.path.dirname(self.pkg_dir),
            "{{ENV_DIR}}": os.path.join(env_base, f"{ENV_PREFIX}{self.pkg_name}"),
            "{{DATA_DIR}}": os.path.join(state_base, f"{DATA_PREFIX}{self.pkg_name}"),
        }
        macros.update(self._resolve_venv_macros(opt_base))
        macros.update(self.extra_macros)
        return macros

    def render(self, command: str) -> str:
        """Заменяет все макросы в строке команды и адаптирует сервисные вызовы под ОС."""
        macros = self.get_macros()
        rendered = str(command)
        for macro, value in macros.items():
            rendered = rendered.replace(macro, value)
        if self.provider:
            rendered = self.provider.translate_hook_command(rendered, self.pkg_name)
        return rendered
