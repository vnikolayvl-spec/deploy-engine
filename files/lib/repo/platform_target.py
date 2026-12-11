"""
Определение, нормализация и сопоставление целевых платформ и ABI (pure / Cython abi3)
для мультиплатформенных репозиториев DeployEngine.
"""
import platform
import re
import sys
from typing import Optional, Tuple

_TARGET_FILENAME_RE = re.compile(
    r"-(linux-x86_64|linux-arm64|darwin-arm64|darwin-x86_64|darwin-universal2)(?:-(abi3))?$"
)


class PlatformTarget:
    """Нормализация тегов платформ (linux-x86_64, linux-arm64, darwin-arm64, darwin-x86_64, darwin-universal2, any)."""

    ARCH_ALIASES = {
        "x86_64": "x86_64",
        "amd64": "x86_64",
        "x64": "x86_64",
        "aarch64": "arm64",
        "arm64": "arm64",
        "universal2": "universal2",
    }

    OS_ALIASES = {
        "linux": "linux",
        "linux2": "linux",
        "darwin": "darwin",
        "macos": "darwin",
        "osx": "darwin",
    }

    KNOWN_TARGETS = frozenset(
        {
            "any",
            "linux-x86_64",
            "linux-arm64",
            "darwin-arm64",
            "darwin-x86_64",
            "darwin-universal2",
        }
    )

    @classmethod
    def detect_host_target(cls) -> str:
        """Определяет канонический тег текущей хост-платформы (например, linux-x86_64 или darwin-arm64)."""
        os_name = cls.OS_ALIASES.get(sys.platform.lower(), sys.platform.lower())
        if os_name.startswith("linux"):
            os_name = "linux"
        elif os_name.startswith("darwin"):
            os_name = "darwin"
        raw_arch = platform.machine().strip().lower()
        arch = cls.ARCH_ALIASES.get(raw_arch, raw_arch or "x86_64")
        return f"{os_name}-{arch}"

    @classmethod
    def normalize_target(cls, raw: Optional[str]) -> str:
        """Нормализует строковый тег целевой платформы к каноническому виду или 'any'."""
        val = str(raw or "").strip().lower().replace("_", "-")
        if not val or val in ("any", "none", "noarch", "all", "pure"):
            return "any"
        # Восстанавливаем x86_64 после замены _ -> -
        val = val.replace("x86-64", "x86_64")
        parts = val.split("-", 1)
        if len(parts) != 2:
            return val
        os_part = cls.OS_ALIASES.get(parts[0], parts[0])
        arch_part = cls.ARCH_ALIASES.get(parts[1], parts[1])
        return f"{os_part}-{arch_part}"

    @classmethod
    def infer_from_filename(cls, filename: str) -> Tuple[str, str]:
        """Извлекает (target, abi) из имени архива (<pkg>-<ver>-<target>-abi3.depkg -> (target, 'abi3'))."""
        base = str(filename or "").strip()
        for ext in (".depkg", ".tar.gz", ".tgz"):
            if base.lower().endswith(ext):
                base = base[: -len(ext)]
                break
        match = _TARGET_FILENAME_RE.search(base.lower())
        if not match:
            return "any", "pure"
        target = cls.normalize_target(match.group(1))
        abi = "abi3" if match.group(2) else "native"
        return target, abi

    @staticmethod
    def parse_python_min(raw: Optional[str]) -> Tuple[int, int]:
        """Парсит минимальную версию Python ('3.10' -> (3, 10))."""
        text = str(raw or "").strip()
        if not text:
            return (0, 0)
        nums = [int(p) for p in re.findall(r"\d+", text)[:2]]
        if len(nums) == 1:
            return (nums[0], 0)
        return (nums[0], nums[1]) if len(nums) == 2 else (0, 0)

    @classmethod
    def match_rank(
        cls,
        entry_target: Optional[str],
        host_target: Optional[str] = None,
        entry_abi: str = "pure",
        python_min: Optional[str] = None,
        host_py: Optional[Tuple[int, int]] = None,
    ) -> int:
        """
        Возвращает приоритет совместимости артефакта с текущим хостом:
        - 3: точное совпадение нативной сборки (например linux-x86_64 == linux-x86_64);
        - 2: универсальная сборка для текущей ОС (darwin-universal2 на darwin-arm64/x86_64);
        - 1: платформонезависимый pure-Python архив ('any');
        - 0: несовместимая сборка (отфильтровывается).
        """
        norm_entry = cls.normalize_target(entry_target)
        norm_host = cls.normalize_target(host_target or cls.detect_host_target())

        if norm_entry == "any":
            return 1

        if entry_abi == "abi3" and python_min:
            cur_py = host_py or (sys.version_info[0], sys.version_info[1])
            req_py = cls.parse_python_min(python_min)
            if cur_py < req_py:
                return 0

        if norm_entry == norm_host:
            return 3
        if norm_entry == "darwin-universal2" and norm_host in ("darwin-arm64", "darwin-x86_64"):
            return 2
        return 0

    @classmethod
    def is_compatible(
        cls,
        entry_target: Optional[str],
        host_target: Optional[str] = None,
        entry_abi: str = "pure",
        python_min: Optional[str] = None,
        host_py: Optional[Tuple[int, int]] = None,
    ) -> bool:
        """Проверяет, подходит ли артефакт для установки на текущий хост."""
        return (
            cls.match_rank(
                entry_target,
                host_target=host_target,
                entry_abi=entry_abi,
                python_min=python_min,
                host_py=host_py,
            )
            > 0
        )
