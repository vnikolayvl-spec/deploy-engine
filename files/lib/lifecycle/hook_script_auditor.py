"""
Статический аудитор скриптов, вызываемых из хуков манифеста (pre_install, post_install,
pre_uninstall, post_uninstall), на предмет команд удаления (rm, find -delete, shutil.rmtree).
"""
import os
import re
import shlex
import sys
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from lib.lifecycle.hook_context import HookContext


class HookScriptAuditor:
    """Анализирует скрипты, вызываемые из хуков манифеста, и запрашивает подтверждение в интерактивном CLI."""

    MANIFEST_HOOKS = ("pre_install", "post_install", "pre_uninstall", "post_uninstall")
    SCRIPT_EXTS = (".sh", ".bash", ".zsh", ".py", ".pl", ".rb")
    INTERPRETERS = {"sh", "bash", "zsh", "dash", "ksh", "python", "python3", "env", "source", "."}

    PATTERNS: List[Tuple[str, re.Pattern]] = [
        ("rm", re.compile(r"(?:^|[;&|()`]\s*|\$\(\s*)(?:sudo\s+|command\s+)?(?:/bin/rm|/usr/bin/rm|rm)(?:\s+|$)")),
        ("find-delete", re.compile(r"\bfind\b[^\n#]*(?:\s-delete\b|\s-exec\s+(?:/bin/|/usr/bin/)?rm\b)")),
        ("py-remove", re.compile(r"\b(?:shutil\.rmtree|os\.remove|os\.unlink)\s*\(")),
        ("path-unlink", re.compile(r"\.unlink\s*\(")),
    ]

    SOURCE_CALL_RE = re.compile(
        r"(?:^|[;&|]\s*)(?:source|\.|sh|bash|zsh|python3?)\s+['\"]?([^\s'\"#;&|]+)['\"]?"
    )

    @classmethod
    def _extract_script_candidates(cls, rendered_cmd: str, pkg_dir: str) -> List[str]:
        """Извлекает пути к существующим локальным скриптам из отрендеренной команды хука."""
        found: List[str] = []
        try:
            tokens = shlex.split(rendered_cmd)
        except ValueError:
            tokens = rendered_cmd.split()

        abs_pkg = os.path.abspath(pkg_dir)
        for idx, raw_tok in enumerate(tokens):
            tok = raw_tok.strip().strip("\"'")
            if not tok or tok.startswith("-"):
                continue
            prev_base = os.path.basename(tokens[idx - 1]) if idx > 0 else ""
            is_script_like = (
                tok.endswith(cls.SCRIPT_EXTS)
                or prev_base in cls.INTERPRETERS
                or tok.startswith(("./", "../", "/"))
            )
            if not is_script_like:
                continue
            cand = tok if os.path.isabs(tok) else os.path.normpath(os.path.join(abs_pkg, tok))
            if os.path.isfile(cand) and cand not in found:
                found.append(cand)
        return found

    @classmethod
    def _scan_script_file(
        cls,
        script_path: str,
        pkg_name: str,
        hook_name: str,
        pkg_dir: str,
        visited: Set[str],
        depth: int = 0,
    ) -> List[Dict[str, Any]]:
        """Рекурсивно сканирует скрипт и подключенные в нём локальные скрипты (до глубины 3)."""
        abs_path = os.path.abspath(script_path)
        if abs_path in visited or depth > 3 or not os.path.isfile(abs_path):
            return []
        visited.add(abs_path)

        try:
            with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except OSError:
            return []

        abs_pkg = os.path.abspath(pkg_dir)
        try:
            rel_script = os.path.relpath(abs_path, abs_pkg)
        except ValueError:
            rel_script = abs_path

        findings: List[Dict[str, Any]] = []
        nested_scripts: List[str] = []

        for line_no, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            for kind, regex in cls.PATTERNS:
                if regex.search(stripped):
                    findings.append(
                        {
                            "pkg_name": pkg_name,
                            "hook_name": hook_name,
                            "script_path": abs_path,
                            "rel_script": rel_script,
                            "line_no": line_no,
                            "line_text": stripped,
                            "kind": kind,
                        }
                    )
                    break

            for match in cls.SOURCE_CALL_RE.finditer(stripped):
                ref = match.group(1).strip()
                if not ref or "$" in ref:
                    continue
                cand = ref if os.path.isabs(ref) else os.path.normpath(os.path.join(os.path.dirname(abs_path), ref))
                if os.path.isfile(cand) and cand.startswith(abs_pkg) and cand not in nested_scripts:
                    nested_scripts.append(cand)

        for nested in nested_scripts:
            findings.extend(
                cls._scan_script_file(nested, pkg_name, hook_name, pkg_dir, visited, depth=depth + 1)
            )
        return findings

    @classmethod
    def audit_package(
        cls,
        pkg: Dict[str, Any],
        provider=None,
        hook_names: Optional[Tuple[str, ...]] = None,
    ) -> List[Dict[str, Any]]:
        """Проверяет все указанные хуки одного пакета и возвращает список найденных вызовов удаления."""
        if not isinstance(pkg, dict):
            return []
        pkg_name = str(pkg.get("name") or "").strip()
        pkg_dir = os.path.abspath(pkg.get("base_dir", "."))
        hook_ctx = HookContext(pkg_name or "pkg", pkg_dir, provider=provider)
        hooks_to_check = hook_names or cls.MANIFEST_HOOKS
        findings: List[Dict[str, Any]] = []

        for hook_name in hooks_to_check:
            raw_hook = pkg.get(hook_name)
            if not raw_hook:
                continue
            commands = raw_hook if isinstance(raw_hook, list) else [str(raw_hook)]
            visited: Set[str] = set()
            for cmd_tpl in commands:
                if not cmd_tpl or not str(cmd_tpl).strip():
                    continue
                rendered = hook_ctx.render(str(cmd_tpl))
                for script_path in cls._extract_script_candidates(rendered, pkg_dir):
                    findings.extend(
                        cls._scan_script_file(script_path, pkg_name, hook_name, pkg_dir, visited)
                    )
        return findings

    @classmethod
    def audit_packages(
        cls,
        engine,
        ordered_packages: List[str],
        hook_names: Optional[Tuple[str, ...]] = None,
    ) -> List[Dict[str, Any]]:
        """Собирает все находки удаления в скриптах хуков по списку пакетов."""
        all_findings: List[Dict[str, Any]] = []
        for pkg_key in ordered_packages:
            if not engine.registry.has(pkg_key):
                continue
            pkg = engine.registry.get(pkg_key)
            all_findings.extend(cls.audit_package(pkg, provider=engine.provider, hook_names=hook_names))
        return all_findings

    @staticmethod
    def format_findings_lines(findings: List[Dict[str, Any]]) -> List[str]:
        """Форматирует находки в компактный читаемый список для CLI и TUI."""
        lines: List[str] = []
        for item in findings:
            lines.append(
                f"  • [{item['pkg_name']} / {item['hook_name']}] "
                f"{item['rel_script']}:{item['line_no']} ({item['kind']}) -> {item['line_text']}"
            )
        return lines

    @staticmethod
    def _default_input(prompt: str) -> str:
        sys.stdout.write(prompt)
        sys.stdout.flush()
        line = sys.stdin.readline()
        if line == "":
            raise KeyboardInterrupt()
        return line.strip()

    @classmethod
    def confirm_in_cli(
        cls,
        engine,
        ordered_packages: List[str],
        hook_names: Optional[Tuple[str, ...]] = None,
        input_fn: Optional[Callable[[str], str]] = None,
    ) -> bool:
        """
        Предполётный аудит скриптов хуков в CLI:
        - В dry-run и TUI пропускается (в TUI вызывается HookAuditModal).
        - В неинтерактивном режиме (--yes / DE_NONINTERACTIVE / non-TTY) разрешает запуск под защитой PATH-обёртки rm.
        - В интерактивном CLI выводит список строк с rm и запрашивает подтверждение [y/N].
        """
        ctx = engine.context
        if ctx.in_tui or ctx.dry_run:
            return True

        findings = cls.audit_packages(engine, ordered_packages, hook_names=hook_names)
        if not findings:
            return True

        header = (
            f"\n❗ Обнаружены команды удаления в скриптах хуков ({len(findings)} шт.).\n"
            "🔒 Во время выполнения будет активна защитная PATH-обёртка rm (логирование и блокировка системных каталогов):"
        )
        ctx.log(header)
        for line in cls.format_findings_lines(findings):
            ctx.log(line)

        explicit_non_interactive = bool(ctx.non_interactive or os.environ.get("DE_NONINTERACTIVE"))
        non_tty = input_fn is None and not sys.stdin.isatty()
        if explicit_non_interactive or non_tty:
            ctx.log("🔒 Неинтерактивный режим: выполнение продолжено под защитой PATH-обёртки rm.")
            return True

        reader = input_fn or cls._default_input
        ans = reader("👉 Разрешить выполнение хуков под защитой rm-обёртки? [y/N]: ").strip().lower()
        if ans in ("y", "yes", "д", "да"):
            ctx.log("✅ Выполнение хуков подтверждено оператором (активна защита rm-обёртки).")
            return True

        ctx.log("❗ Операция отменена пользователем после аудита скриптов хуков.")
        return False
