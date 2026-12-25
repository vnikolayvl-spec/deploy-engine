"""
Сервис применения изменений .env без переустановки пакета и уведомления/перезапуска демонов
(поддерживает декларативную политику on_env_change, Linux systemd и пересборку .plist на macOS launchd).
"""
import hashlib
import os
import plistlib
import shlex
import shutil
from typing import Any, Dict, List, Optional

from lib.env.env_generator import EnvGenerator
from lib.providers.systemd_to_plist_converter import SystemdToPlistConverter


class EnvReloadService:
    """Применяет изменения .env к системе и выполняет политику on_env_change (restart/reload/apply/command/none)."""

    def __init__(self, engine):
        self.engine = engine

    @staticmethod
    def file_sha256(path: Optional[str]) -> Optional[str]:
        """Возвращает SHA-256 файла или None, если файл недоступен."""
        if not path or not os.path.isfile(path):
            return None
        try:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            return h.hexdigest()
        except OSError:
            return None

    @staticmethod
    def normalize_policy(raw_policy: Any) -> Dict[str, Any]:
        """Нормализует поле on_env_change манифеста (строка или словарь)."""
        if not raw_policy:
            return {"action": "auto", "command": None, "units": []}
        if isinstance(raw_policy, str):
            return {"action": raw_policy.strip().lower() or "auto", "command": None, "units": []}
        if isinstance(raw_policy, dict):
            return {
                "action": str(raw_policy.get("action") or "auto").strip().lower(),
                "command": raw_policy.get("command"),
                "units": list(raw_policy.get("units") or []),
            }
        return {"action": "auto", "command": None, "units": []}

    def _collect_service_files(self, canonical_name: str, pkg_info: Optional[Dict[str, Any]]) -> List[str]:
        """Собирает установленные файлы служб (.service / .plist) пакета из state.json и манифеста."""
        state_entry = self.engine.state_repo.get_installed_package(canonical_name) or {}
        files: List[str] = [str(f) for f in (state_entry.get("files") or []) if f]
        if pkg_info:
            base_dir = pkg_info.get("base_dir", ".")
            for u_name, u_spec in (pkg_info.get("units") or {}).items():
                try:
                    _, dest, _, u_type = self.engine.path_resolver.resolve(canonical_name, u_name, u_spec, base_dir)
                    if dest and dest not in files and (u_type in ("unit", "service", "plist") or dest.endswith((".service", ".plist"))):
                        files.append(dest)
                except Exception:
                    continue
        if self.engine.provider.uses_launchd_plist():
            return [f for f in files if f.endswith(".plist")]
        return [f for f in files if f.endswith(".service")]

    @staticmethod
    def _is_persistent_systemd_service(service_path: str) -> bool:
        """Возвращает True, если systemd .service является фоновым демоном (не разовым Type=oneshot)."""
        if not os.path.isfile(service_path):
            return True
        try:
            with open(service_path, "r", encoding="utf-8", errors="replace") as f:
                sections = SystemdToPlistConverter.parse_ini_sections(f.read())
            srv = sections.get("Service", {})
            s_type = (srv.get("Type", ["simple"])[-1]).strip().lower()
            remain = (srv.get("RemainAfterExit", ["no"])[-1]).strip().lower()
            if s_type == "oneshot" and remain not in ("yes", "true", "1"):
                return False
            return True
        except Exception:
            return True

    @staticmethod
    def _service_uses_env_file(service_path: str) -> bool:
        """Проверяет, использует ли .service директиву EnvironmentFile=."""
        if not os.path.isfile(service_path):
            return False
        try:
            with open(service_path, "r", encoding="utf-8", errors="replace") as f:
                sections = SystemdToPlistConverter.parse_ini_sections(f.read())
            return bool(sections.get("Service", {}).get("EnvironmentFile"))
        except Exception:
            return False

    def _refresh_macos_plists(self, canonical_name: str, plist_paths: List[str], env_path: Optional[str], base_dir: str) -> List[str]:
        """Обновляет EnvironmentVariables в установленных .plist файлах macOS и перезагружает их через launchctl."""
        new_env = SystemdToPlistConverter.parse_env_file(env_path)
        reloaded: List[str] = []
        for plist_path in plist_paths:
            if not os.path.isfile(plist_path):
                continue
            if not self.engine.context.dry_run:
                try:
                    with open(plist_path, "rb") as pf:
                        pdata = plistlib.load(pf)
                    if isinstance(pdata, dict):
                        cur_env = dict(pdata.get("EnvironmentVariables") or {})
                        cur_env.update(new_env)
                        if cur_env:
                            pdata["EnvironmentVariables"] = cur_env
                        tmp = f"{plist_path}.tmp"
                        with open(tmp, "wb") as tf:
                            plistlib.dump(pdata, tf, fmt=plistlib.FMT_XML, sort_keys=False)
                        os.replace(tmp, plist_path)
                except Exception as err:
                    self.engine.context.log(f"❗ Не удалось обновить EnvironmentVariables в {plist_path}: {err}")
            cmds = [
                f"launchctl unload -w {shlex.quote(plist_path)} 2>/dev/null || true",
                f"launchctl load -w {shlex.quote(plist_path)}",
            ]
            self.engine.hook_executor.run_hook("on_env_change", cmds, canonical_name, base_dir)
            reloaded.append(os.path.basename(plist_path))
        return reloaded

    def trigger_on_env_change(self, canonical_name: str, dest_env_path: Optional[str] = None) -> Dict[str, Any]:
        """Выполняет политику on_env_change после изменения системного .env."""
        pkg_info = self.engine.registry.get(canonical_name) if self.engine.registry.has(canonical_name) else None
        base_dir = pkg_info.get("base_dir", ".") if pkg_info else "."
        policy = self.normalize_policy((pkg_info or {}).get("on_env_change"))
        action = policy["action"]

        if action == "none":
            msg = f"🔒 Политика on_env_change=none для '{canonical_name}': перезапуск служб не требуется."
            self.engine.context.log(msg)
            return {"ok": True, "action": "none", "units": [], "message": msg}

        if action == "command" and policy.get("command"):
            self.engine.hook_executor.run_hook("on_env_change", policy["command"], canonical_name, base_dir)
            msg = f"🔄 Выполнена команда on_env_change для '{canonical_name}'."
            return {"ok": True, "action": "command", "units": [], "message": msg}

        if action == "apply":
            cmd = policy.get("command") or f"{shlex.quote(canonical_name)} --apply"
            self.engine.hook_executor.run_hook("on_env_change", cmd, canonical_name, base_dir)
            msg = f"🔄 Выполнено применение конфигурации (--apply) для '{canonical_name}'."
            return {"ok": True, "action": "apply", "units": [], "message": msg}

        service_files = self._collect_service_files(canonical_name, pkg_info)
        explicit_units = [str(u).strip() for u in (policy.get("units") or []) if str(u).strip()]

        if self.engine.provider.uses_launchd_plist():
            reloaded = self._refresh_macos_plists(canonical_name, service_files, dest_env_path, base_dir)
            if reloaded:
                msg = f"🔄 Обновлены .plist и перезагружены службы launchd ({canonical_name}): {', '.join(reloaded)}"
                self.engine.context.log(msg)
                return {"ok": True, "action": "restart", "units": reloaded, "message": msg}
            msg = f"💡 У пакета '{canonical_name}' нет фоновых служб launchd; изменения .env сохранены."
            self.engine.context.log(msg)
            return {"ok": True, "action": "none", "units": [], "message": msg}

        target_units: List[str] = list(explicit_units)
        uses_env_file = False
        if not target_units:
            for srv_path in service_files:
                if action == "auto" and not self._is_persistent_systemd_service(srv_path):
                    continue
                if self._service_uses_env_file(srv_path):
                    uses_env_file = True
                target_units.append(os.path.basename(srv_path))

        if not target_units:
            msg = f"💡 У пакета '{canonical_name}' не обнаружено фоновых демонов для перезапуска; системный .env обновлён."
            self.engine.context.log(msg)
            return {"ok": True, "action": "none", "units": [], "message": msg}

        if action == "reload":
            if uses_env_file:
                self.engine.context.log(
                    f"💡 Напоминание: systemctl reload не перечитывает EnvironmentFile= в systemd; "
                    f"если демон не подхватил новые переменные, используйте restart."
                )
            cmds = [f"systemctl reload {shlex.quote(u)} 2>/dev/null || systemctl restart {shlex.quote(u)}" for u in target_units]
            self.engine.hook_executor.run_hook("on_env_change", cmds, canonical_name, base_dir)
            msg = f"🔄 Перезагружены службы ({canonical_name}): {', '.join(target_units)}"
            return {"ok": True, "action": "reload", "units": target_units, "message": msg}

        cmds = [f"systemctl restart {shlex.quote(u)}" for u in target_units]
        self.engine.hook_executor.run_hook("on_env_change", cmds, canonical_name, base_dir)
        msg = f"🔄 Перезапущены службы ({canonical_name}): {', '.join(target_units)}"
        self.engine.context.log(msg)
        return {"ok": True, "action": "restart", "units": target_units, "message": msg}

    def _resolve_env_mode(self, canonical_name: str, dest_path: str) -> tuple[int, bool]:
        """Возвращает (mode, mode_explicit) для .env файла из манифеста или текущих прав на диске."""
        if self.engine.registry.has(canonical_name):
            pkg = self.engine.registry.get(canonical_name)
            base_dir = pkg.get("base_dir", ".")
            for u_name, u_spec in (pkg.get("units") or {}).items():
                if (u_spec or {}).get("type") == "env" or u_name.endswith(".env") or u_name == "deploy.env":
                    _, _, mode, _ = self.engine.path_resolver.resolve(canonical_name, u_name, u_spec, base_dir)
                    return mode, self.engine.path_resolver.has_explicit_mode(u_spec)
        if os.path.isfile(dest_path):
            try:
                return os.stat(dest_path).st_mode & 0o7777, False
            except OSError:
                pass
        return 0o600, False

    def apply_env_and_reload(self, pkg_query: str, from_preset: bool = False) -> Dict[str, Any]:
        """Применяет локальный пресет (при наличии) в системный .env, запускает on_env_change и событие pkg.env_changed."""
        from lib.env.env_config_editor import EnvConfigEditor

        editor = EnvConfigEditor(self.engine)
        canonical_name, src_path, dest_path, preset_path = editor._resolve_env_paths(pkg_query)
        if not canonical_name:
            warn = self.engine.target_validator.format_missing_warning(pkg_query)
            self.engine.context.log(warn)
            return {"ok": False, "action": "none", "units": [], "message": warn}

        if not dest_path:
            warn = f"❗ Системный .env для пакета '{canonical_name}' не найден (пакет не имеет .env или не установлен)."
            self.engine.context.log(warn)
            return {"ok": False, "action": "none", "units": [], "message": warn}

        if from_preset or (preset_path and os.path.isfile(preset_path) and not os.path.isfile(dest_path)):
            if not preset_path or not os.path.isfile(preset_path):
                warn = f"❗ Пресет .env для '{canonical_name}' не найден ({preset_path})."
                self.engine.context.log(warn)
                return {"ok": False, "action": "none", "units": [], "message": warn}
            if not self.engine.context.dry_run:
                try:
                    env_mode, mode_explicit = self._resolve_env_mode(canonical_name, dest_path)
                    self.engine.env_manager._ensure_env_dir(
                        os.path.dirname(dest_path), env_mode, mode_explicit=mode_explicit
                    )
                    if os.path.isfile(dest_path):
                        shutil.copy2(dest_path, f"{dest_path}.de_bak")
                    with open(preset_path, "r", encoding="utf-8") as sf:
                        preset_text = sf.read()
                    sys_text, _ = EnvGenerator.materialize_env_text(preset_text, for_system=True)
                    self.engine.env_manager._atomic_write(dest_path, sys_text, mode=env_mode)
                    self.engine.context.log(f"✅ Пресет применён в системный .env: {dest_path} (mode {oct(env_mode)})")
                except PermissionError:
                    warn = (
                        f"❗ Нет прав на запись системного файла '{dest_path}'. "
                        f"Выполните с sudo: sudo deploy-engine config {canonical_name} --apply"
                    )
                    self.engine.context.log(warn)
                    return {"ok": False, "action": "none", "units": [], "message": warn}
            else:
                self.engine.context.log(f"🔎 [DRY-RUN] Применение пресета {preset_path} -> {dest_path}")

        res = self.trigger_on_env_change(canonical_name, dest_env_path=dest_path)
        if res.get("ok") and hasattr(self.engine, "event_bus") and self.engine.event_bus:
            self.engine.event_bus.emit_lifecycle(
                "pkg.env_changed", canonical_name, payload={"package": canonical_name, "env_path": dest_path}
            )
        return res
