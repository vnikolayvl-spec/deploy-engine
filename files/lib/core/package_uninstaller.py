"""
Менеджер удаления пакетов (deploy-engine uninstall):
остановка служб, удаление файлов и изолированного venv, очистка manifest-подписок шины и событие pkg.uninstalled.
"""
import os
import shlex
from typing import List

from lib.config import DATA_PREFIX, ENV_PREFIX
from lib.core.deploy_engine_error import DeployEngineError
from lib.installer.file_installer import FileInstaller
from lib.lifecycle.hook_script_auditor import HookScriptAuditor


class PackageUninstaller:
    """Транзакционно-безопасное удаление установленного пакета с учётом --purge и EventBus."""

    def __init__(self, engine):
        self.engine = engine

    def _stop_package_services(self, canonical_name: str, files_to_remove: List[str], base_dir: str) -> bool:
        use_plist = self.engine.provider.uses_launchd_plist()
        stop_cmds = [
            f"launchctl unload -w {shlex.quote(f)} 2>/dev/null || true"
            if (use_plist and f.endswith(".plist"))
            else f"systemctl disable --now {shlex.quote(os.path.basename(f))} 2>/dev/null || true"
            for f in files_to_remove
            if (use_plist and f.endswith(".plist")) or f.endswith((".service", ".timer"))
        ]
        if stop_cmds:
            self.engine.hook_executor.run_hook("stop_services", stop_cmds, canonical_name, base_dir)
        return any(f.endswith((".service", ".timer")) for f in files_to_remove) and not use_plist

    def uninstall_package(self, pkg_name: str) -> bool:
        """Удаляет пакет, останавливает службы, снимает manifest-подписки и эмитит pkg.uninstalled."""
        eng = self.engine
        raw_target = (pkg_name or "").strip()
        if not raw_target or "*" in raw_target or raw_target in (".", "..", "/"):
            raise DeployEngineError("Некорректное или пустое имя пакета для удаления.")
        pkg_info = eng.registry.get(raw_target) if eng.registry.has(raw_target) else None
        canonical_name, base_dir = (
            (pkg_info["name"].strip(), pkg_info.get("base_dir", "."))
            if pkg_info
            else (raw_target.split("/")[-1].strip(), ".")
        )
        if not canonical_name or "/" in canonical_name or "*" in canonical_name or canonical_name in (".", ".."):
            raise DeployEngineError(f"Некорректное каноническое имя пакета для удаления: '{canonical_name}'")

        paths, state_entry = eng.provider.get_paths(), eng.state_repo.get_installed_package(canonical_name)
        if not pkg_info and state_entry and state_entry.get("manifest_path"):
            if eng.registry.register_external_manifest(state_entry["manifest_path"], canonical_name):
                pkg_info = eng.registry.get(canonical_name)
                base_dir = pkg_info.get("base_dir", ".")

        raw_files = list(state_entry.get("files", []) if state_entry else [])
        for u_name, u_spec in (pkg_info.get("units", {}) if pkg_info else {}).items():
            _, dest, _, _ = eng.path_resolver.resolve(canonical_name, u_name, u_spec, base_dir)
            if dest and dest not in raw_files:
                raw_files.append(dest)
        files_to_remove = list(dict.fromkeys([str(f).strip() for f in raw_files if f and str(f).strip()]))

        if not state_entry and not pkg_info and not files_to_remove:
            eng.context.log(f"\n🧹 Удаление пакета: {canonical_name}\n{eng.target_validator.format_missing_warning(canonical_name)}")
            return False
        if pkg_info and not HookScriptAuditor.confirm_in_cli(eng, [canonical_name], hook_names=("pre_uninstall", "post_uninstall")):
            return False

        data_pkg_dir = os.path.join(paths["state_dir"], f"{DATA_PREFIX}{canonical_name}")
        with eng.context.package_operation_log("" if eng.context.purge else data_pkg_dir, canonical_name, "uninstall"):
            eng.context.log(f"\n🧹 Удаление пакета: {canonical_name}")
            has_systemd = self._stop_package_services(canonical_name, files_to_remove, base_dir)
            if pkg_info and pkg_info.get("pre_uninstall"):
                eng.hook_executor.run_hook("pre_uninstall", pkg_info["pre_uninstall"], canonical_name, base_dir)

            opt_pkg_dir = os.path.join(paths.get("opt_dir", "/opt"), f"de_{canonical_name}")
            for dest_file in reversed(files_to_remove):
                is_protected = (
                    dest_file == opt_pkg_dir
                    or (
                        (paths["env_path"] in dest_file or "/etc/default/" in dest_file or paths["state_dir"] in dest_file or "/var/lib/" in dest_file)
                        and not eng.context.purge
                    )
                )
                if not is_protected:
                    eng.file_installer.remove_file(dest_file)

            iso_venv = os.path.join(opt_pkg_dir, "venv")
            if canonical_name != "deploy-engine" and os.path.isdir(iso_venv):
                eng.file_installer.remove_file(iso_venv)
            if os.path.isdir(opt_pkg_dir) and FileInstaller.is_safe_to_remove(opt_pkg_dir) and not os.listdir(opt_pkg_dir):
                eng.file_installer.remove_file(opt_pkg_dir)
            if has_systemd:
                eng.hook_executor.run_hook("daemon_reload", ["systemctl daemon-reload 2>/dev/null || true"], canonical_name, base_dir)

            eng.env_manager.remove_env(canonical_name, purge=eng.context.purge)
            eng.file_installer.data_installer.remove_data(canonical_name, purge=eng.context.purge)
            if not eng.context.dry_run:
                eng.event_bus.store.unregister_package_events(canonical_name)
            if pkg_info and pkg_info.get("post_uninstall"):
                eng.hook_executor.run_hook("post_uninstall", pkg_info["post_uninstall"], canonical_name, base_dir)
            eng.state_repo.mark_uninstalled(canonical_name)
            eng.event_bus.emit_lifecycle("pkg.uninstalled", canonical_name, payload={"purge": bool(eng.context.purge)})

            rem_dirs = [d for d in (os.path.join(paths["env_path"], f"{ENV_PREFIX}{canonical_name}"), data_pkg_dir, opt_pkg_dir) if os.path.exists(d)]
            if rem_dirs:
                eng.context.log(f"📌 Оставшиеся системные каталоги пакета '{canonical_name}': {', '.join(rem_dirs)}")
                eng.context.log(f"👉 Для их ручного удаления выполните: sudo rm -rf {' '.join(shlex.quote(d) for d in rem_dirs)}")
            eng.context.log(f"✅ Пакет {canonical_name} успешно удален.")
        return True
