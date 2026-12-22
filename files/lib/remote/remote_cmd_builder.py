"""
Чистые вспомогательные функции формирования удаленных SSH-команд и отбора локальных файлов
для RemoteDeployer (lib/remote/remote_cmd_builder.py).
"""
import os
import shlex
import sys
from typing import Any, Dict, List, Optional, Tuple


def build_remote_sudo_exec(remote_engine_dir: str, cmd_tail: str) -> str:
    """Формирует команду запуска deploy-engine на удаленном сервере (без sudo, если удаленный пользователь root)."""
    q_eng = shlex.quote(remote_engine_dir)
    return (
        f"cd {q_eng} && "
        "ENTRY=$([ -f main.py ] && echo main.py || echo deploy.py) && "
        'SUDO=$([ "$(id -u)" -eq 0 ] && echo "" || echo "sudo") && '
        f'$SUDO python3 "$ENTRY" {cmd_tail}'
    ).strip()


def should_use_interactive_tty(context: Any) -> bool:
    """Возвращает True, если удаленный SSH-вызов может запрашивать пароль sudo через интерактивный TTY."""
    if getattr(context, "json_output", False) or getattr(context, "non_interactive", False):
        return False
    if getattr(context, "in_tui", False):
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def build_remote_cli_flags(context: Any, action: str = "", extra_args: Any = None) -> str:
    """Формирует строку флагов CLI для удаленного вызова main.py (включая флаги repo и точечных юнитов)."""
    flag_map = [
        ("--dry-run", getattr(context, "dry_run", False)),
        ("--purge", getattr(context, "purge", False)),
        ("--clean-env", getattr(context, "clean_env", False)),
        ("--rescan", getattr(context, "rescan", False)),
        ("--json", getattr(context, "json_output", False)),
        ("--verbose", getattr(context, "verbose", False)),
        ("--yes", bool(getattr(context, "non_interactive", False) or getattr(context, "in_tui", False))),
        ("--list", bool(getattr(context, "list_backups", False))),
    ]
    flags = [f for f, cond in flag_map if cond]
    if getattr(context, "comment", ""):
        flags.append(f"--comment {shlex.quote(context.comment)}")
    if getattr(context, "backup_selector", None):
        flags.append(f"--backup {shlex.quote(str(context.backup_selector))}")

    if extra_args is not None:
        if action == "repo":
            tag = getattr(extra_args, "repo_tag", None)
            if tag and tag != "repo":
                flags.append(f"--tag {shlex.quote(str(tag))}")
            prio = getattr(extra_args, "repo_priority", None)
            if prio is not None and int(prio) != 100:
                flags.append(f"--priority {int(prio)}")
            token_env = getattr(extra_args, "token_env", None)
            if token_env:
                flags.append(f"--token-env {shlex.quote(str(token_env))}")
            base_url = getattr(extra_args, "base_url", None)
            if base_url:
                flags.append(f"--base-url {shlex.quote(str(base_url))}")
        elif action in ("install", "reinstall"):
            only_units = getattr(extra_args, "only_units", None)
            if only_units:
                flags.append(f"--only {shlex.quote(str(only_units))}")
            unit_type = getattr(extra_args, "unit_type", None)
            if unit_type:
                flags.append(f"--unit-type {shlex.quote(str(unit_type))}")
            if getattr(extra_args, "with_hooks", False):
                flags.append("--with-hooks")
    return " ".join(flags)


def collect_local_sync_items(
    targets: List[str],
    engine: Any,
    local_env_dir: str,
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """
    Собирает только локальные папки пакетов (не из удаленных репозиториев) и локальные .env-пресеты
    для передачи в серверный deploy-engine в Full Mode.
    """
    pkg_dirs: Dict[str, str] = {}
    env_files: Dict[str, str] = {}
    if engine and getattr(engine, "registry", None):
        to_collect = list(targets)
        try:
            valid = [t for t in targets if engine.registry.has(t)]
            if valid:
                to_collect = engine.dep_graph.resolve_order(valid)
        except Exception:
            pass
        for t in to_collect:
            if not engine.registry.has(t):
                continue
            p_info = engine.registry.get(t)
            pname = p_info.get("name", t.split("/")[-1])
            is_remote_repo = bool(p_info.get("repo_name") or p_info.get("archive_path") or p_info.get("source") == "repo")
            bdir = p_info.get("base_dir", "")
            if not is_remote_repo and bdir and os.path.isdir(bdir):
                rel_folder = p_info.get("folder_path", "")
                rel_dest = os.path.join(rel_folder, pname) if rel_folder else pname
                pkg_dirs[rel_dest] = os.path.abspath(bdir)
            preset = os.path.join(local_env_dir, f"{pname}.env")
            if os.path.isfile(preset):
                env_files[f"{pname}.env"] = preset

    if os.path.isdir(local_env_dir):
        for fname in os.listdir(local_env_dir):
            if fname.endswith(".env") and fname not in env_files:
                env_files[fname] = os.path.join(local_env_dir, fname)

    return pkg_dirs, env_files
