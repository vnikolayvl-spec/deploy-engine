"""
Runtime PATH-обёртка для команды rm во время выполнения хуков пакета:
- перехватывает вызовы rm из дочерних скриптов хуков;
- канонизирует пути через realpath и безусловно блокирует удаление системных корней и путей глубиной < 2;
- записывает каждый фактический вызов rm в операционный лог пакета.
"""
import os
import shutil
import stat
import sys
import tempfile
from contextlib import contextmanager
from typing import Callable, Dict, Iterator, Optional


_SHIM_TEMPLATE = r'''#!{python_exe}
import os
import subprocess
import sys

PROTECTED_PATHS = {{
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64",
    "/opt", "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/tmp",
    "/usr", "/var", "/System", "/Applications", "/Library", "/Users",
    "/private", "/private/etc", "/private/var", "/private/tmp",
}}


def _is_forbidden(raw_target: str) -> tuple:
    if not raw_target or raw_target in ("/", ".", ".."):
        return True, f"запрещённый путь '{{raw_target}}'"
    abs_p = os.path.normpath(os.path.abspath(raw_target))
    real_p = os.path.normpath(os.path.realpath(raw_target))
    for label, candidate in (("path", abs_p), ("realpath", real_p)):
        if candidate in PROTECTED_PATHS:
            return True, f"{{label}}='{{candidate}}' входит в список защищённых системных каталогов"
        parts = [seg for seg in candidate.split("/") if seg]
        if len(parts) < 2:
            return True, f"{{label}}='{{candidate}}' имеет недопустимо малую глубину (< 2)"
    return False, real_p


def _append_audit(log_file: str, line: str) -> None:
    if not log_file:
        return
    try:
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def main() -> int:
    real_rm = os.environ.get("DE_RM_GUARD_REAL_RM", "/bin/rm")
    log_file = os.environ.get("DE_RM_GUARD_LOG", "")
    pkg_name = os.environ.get("DE_RM_GUARD_PKG", "unknown")
    args = sys.argv[1:]

    targets = []
    after_double_dash = False
    for tok in args:
        if not after_double_dash and tok == "--":
            after_double_dash = True
            continue
        if not after_double_dash and tok.startswith("-") and tok != "-":
            continue
        targets.append(tok)

    resolved_list = []
    for target in targets:
        forbidden, info = _is_forbidden(target)
        if forbidden:
            msg = (
                f"🛑 [rm-guard][{{pkg_name}}] БЛОКИРОВКА опасного удаления: "
                f"rm {{' '.join(args)}} ({{info}})"
            )
            _append_audit(log_file, msg)
            sys.stderr.write(msg + "\n")
            return 126
        resolved_list.append(info)

    summary = f"🔒 [rm-guard][{{pkg_name}}] rm {{' '.join(args)}}"
    if resolved_list:
        summary += f" -> {{', '.join(resolved_list)}}"
    _append_audit(log_file, summary)

    if not os.path.isfile(real_rm):
        sys.stderr.write(f"rm-guard: системный бинарник '{{real_rm}}' не найден\n")
        return 127
    return subprocess.call([real_rm] + args)


if __name__ == "__main__":
    sys.exit(main())
'''


class RmGuardRunner:
    """Создаёт временную PATH-обёртку rm на время выполнения хука и транслирует её аудит-лог."""

    @staticmethod
    def _find_real_rm() -> str:
        """Возвращает путь к системному бинарнику rm."""
        for candidate in ("/bin/rm", "/usr/bin/rm"):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return shutil.which("rm") or "/bin/rm"

    @classmethod
    @contextmanager
    def guard_env(
        cls,
        base_env: Optional[Dict[str, str]],
        pkg_name: str,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> Iterator[Dict[str, str]]:
        """
        Контекстный менеджер, подготавливающий временную директорию с защитным shim-бинарником rm
        в начале PATH. После выхода из блока отправляет записи аудита в log_fn и удаляет temp-каталог.
        """
        guard_dir = tempfile.mkdtemp(prefix="de_rm_guard_")
        log_file = os.path.join(guard_dir, "rm_audit.log")
        shim_path = os.path.join(guard_dir, "rm")
        real_rm = cls._find_real_rm()

        try:
            shim_code = _SHIM_TEMPLATE.format(python_exe=sys.executable)
            with open(shim_path, "w", encoding="utf-8") as fh:
                fh.write(shim_code)
            os.chmod(shim_path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)

            env = dict(os.environ if base_env is None else base_env)
            old_path = env.get("PATH", "")
            env["PATH"] = f"{guard_dir}{os.pathsep}{old_path}" if old_path else guard_dir
            env["DE_RM_GUARD_REAL_RM"] = real_rm
            env["DE_RM_GUARD_LOG"] = log_file
            env["DE_RM_GUARD_PKG"] = pkg_name
            yield env
        finally:
            if callable(log_fn) and os.path.isfile(log_file):
                try:
                    with open(log_file, "r", encoding="utf-8", errors="replace") as lf:
                        for raw_line in lf:
                            line = raw_line.strip()
                            if line:
                                log_fn(line)
                except OSError:
                    pass
            shutil.rmtree(guard_dir, ignore_errors=True)
