"""
Безопасный загрузчик пакетных архивов (.depkg, .tar.gz, .tgz):
- индексирует manifest.json внутри архива без распаковки (через tarfile);
- безопасно распаковывает во временный staging-каталог с защитой от path-traversal и symlink-escape;
- сохраняет локальную копию manifest.json в каталог данных пакета для автономного удаления/управления.
"""
import json
import os
import shutil
import tarfile
import tempfile
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional, Tuple

from lib.core.deploy_engine_error import DeployEngineError


class ArchivePackageLoader:
    """Чтение манифестов и безопасная staging-распаковка архивов пакетов .depkg и .tar.gz."""

    ARCHIVE_EXTS = (".depkg", ".tar.gz", ".tgz")

    @classmethod
    def is_archive_filename(cls, path: str) -> bool:
        """Возвращает True, если имя файла имеет расширение пакетного архива (.depkg / .tar.gz / .tgz)."""
        low = str(path or "").lower()
        return any(low.endswith(ext) for ext in cls.ARCHIVE_EXTS)

    @classmethod
    def strip_archive_ext(cls, filename: str) -> str:
        """Удаляет расширение архива из имени файла."""
        low = filename.lower()
        for ext in cls.ARCHIVE_EXTS:
            if low.endswith(ext):
                return filename[: -len(ext)]
        return filename

    @classmethod
    def _find_manifest_member(cls, tf: tarfile.TarFile) -> Optional[Tuple[tarfile.TarInfo, str]]:
        """Находит ближайший к корню manifest.json внутри tar-архива и возвращает (TarInfo, prefix_dir)."""
        candidates = []
        for member in tf.getmembers():
            if not member.isfile():
                continue
            norm = os.path.normpath(member.name).lstrip("./")
            parts = [p for p in norm.split("/") if p]
            if parts and parts[-1] == "manifest.json" and len(parts) <= 2:
                prefix = parts[0] if len(parts) == 2 else ""
                candidates.append((len(parts), member, prefix))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        _, best_member, prefix = candidates[0]
        return best_member, prefix

    @classmethod
    def has_manifest(cls, archive_path: str) -> bool:
        """Быстро проверяет, содержит ли архив manifest.json."""
        if not os.path.isfile(archive_path) or not cls.is_archive_filename(archive_path):
            return False
        try:
            with tarfile.open(archive_path, "r:*") as tf:
                return cls._find_manifest_member(tf) is not None
        except Exception:
            return False

    @classmethod
    def read_manifest(cls, archive_path: str, parser) -> Optional[Dict[str, Any]]:
        """Считывает и нормализует manifest.json из архива без распаковки на диск."""
        abs_arch = os.path.abspath(archive_path)
        if not os.path.isfile(abs_arch) or not cls.is_archive_filename(abs_arch):
            return None
        try:
            st = os.stat(abs_arch)
            with tarfile.open(abs_arch, "r:*") as tf:
                found = cls._find_manifest_member(tf)
                if not found:
                    return None
                member, prefix = found
                f_obj = tf.extractfile(member)
                if f_obj is None:
                    return None
                raw_text = f_obj.read().decode("utf-8").strip()
                data = json.loads(raw_text) if raw_text else {}
        except Exception:
            return None

        if not isinstance(data, dict):
            return None

        arch_dir = os.path.dirname(abs_arch)
        parsed = parser.normalize_manifest(data, base_dir=arch_dir)
        if parsed.get("is_category"):
            return None

        meta = {
            "is_archive": True,
            "archive_path": abs_arch,
            "archive_prefix": prefix,
            "archive_mtime": float(st.st_mtime),
            "archive_size": int(st.st_size),
            "manifest_path": abs_arch,
            "source_type": "archive",
        }
        if parsed.get("is_multi_package"):
            parsed.update(meta)
            for sub in parsed.get("packages", {}).values():
                sub.update(meta)
        else:
            parsed.update(meta)
        return parsed

    @classmethod
    def is_cached_archive_valid(cls, pkg_data: Dict[str, Any]) -> bool:
        """Проверяет актуальность кэшированной записи архива по (mtime, size)."""
        arch_path = pkg_data.get("archive_path")
        if not arch_path:
            return True
        if not os.path.isfile(arch_path):
            return False
        try:
            st = os.stat(arch_path)
            return (
                abs(float(st.st_mtime) - float(pkg_data.get("archive_mtime") or 0.0)) < 1e-6
                and int(st.st_size) == int(pkg_data.get("archive_size") or -1)
            )
        except OSError:
            return False

    @classmethod
    def _validate_tar_member(cls, member: tarfile.TarInfo, dest_real: str) -> None:
        """Проверяет безопасность каждого элемента tar-архива до распаковки."""
        raw_name = member.name or ""
        if not raw_name or raw_name.startswith("/") or "\x00" in raw_name:
            raise DeployEngineError(f"Небезопасный путь в архиве: '{raw_name}'")
        if ".." in raw_name.replace("\\", "/").split("/"):
            raise DeployEngineError(f"Обнаружен выход за пределы каталога (path traversal) в архиве: '{raw_name}'")
        if member.isdev() or member.isfifo():
            raise DeployEngineError(f"Запрещённый тип узла (device/FIFO) в архиве: '{raw_name}'")

        target_abs = os.path.realpath(os.path.join(dest_real, raw_name))
        if target_abs != dest_real and not target_abs.startswith(dest_real + os.sep):
            raise DeployEngineError(f"Целевой путь выходит за пределы staging-каталога: '{raw_name}'")

        if member.issym() or member.islnk():
            link_target = member.linkname or ""
            if os.path.isabs(link_target):
                raise DeployEngineError(f"Абсолютная ссылка в архиве запрещена: '{raw_name}' -> '{link_target}'")
            parent_dir = os.path.dirname(target_abs) if member.issym() else dest_real
            resolved_link = os.path.realpath(os.path.join(parent_dir, link_target))
            if resolved_link != dest_real and not resolved_link.startswith(dest_real + os.sep):
                raise DeployEngineError(f"Ссылка в архиве ведёт за пределы staging-каталога: '{raw_name}' -> '{link_target}'")

    @classmethod
    def safe_extract(cls, archive_path: str, dest_dir: str, archive_prefix: str = "") -> str:
        """Безопасно распаковывает архив в dest_dir и возвращает путь к base_dir с manifest.json."""
        abs_arch = os.path.abspath(archive_path)
        if not os.path.isfile(abs_arch):
            raise DeployEngineError(f"Архив пакета не найден: {abs_arch}")
        dest_real = os.path.realpath(dest_dir)
        os.makedirs(dest_real, exist_ok=True)

        try:
            with tarfile.open(abs_arch, "r:*") as tf:
                members = tf.getmembers()
                for member in members:
                    cls._validate_tar_member(member, dest_real)
                for member in members:
                    tf.extract(member, path=dest_real, set_attrs=False)
                    target = os.path.join(dest_real, member.name)
                    if member.isfile() and os.path.isfile(target):
                        try:
                            os.chmod(target, member.mode & 0o777)
                        except OSError:
                            pass
        except DeployEngineError:
            raise
        except Exception as err:
            raise DeployEngineError(f"Ошибка распаковки архива '{abs_arch}': {err}")

        if archive_prefix:
            prefixed = os.path.join(dest_real, archive_prefix)
            if os.path.isfile(os.path.join(prefixed, "manifest.json")):
                return prefixed
        if os.path.isfile(os.path.join(dest_real, "manifest.json")):
            return dest_real
        for entry in sorted(os.listdir(dest_real)):
            cand = os.path.join(dest_real, entry)
            if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "manifest.json")):
                return cand
        raise DeployEngineError(f"В распакованном архиве '{abs_arch}' не найден manifest.json.")

    @classmethod
    @contextmanager
    def stage_archive(cls, archive_path: str, archive_prefix: str = "") -> Iterator[str]:
        """Распаковывает архив во временный staging-каталог и удаляет его после выхода из блока."""
        stage_root = tempfile.mkdtemp(prefix="de_pkg_stage_")
        try:
            yield cls.safe_extract(archive_path, stage_root, archive_prefix=archive_prefix)
        finally:
            shutil.rmtree(stage_root, ignore_errors=True)

    @staticmethod
    def persist_manifest_snapshot(base_dir: str, data_pkg_dir: str, dry_run: bool = False) -> str:
        """Сохраняет копию manifest.json в /var/lib/de_<pkg>/manifest.json для автономного удаления/инфо."""
        src_mf = os.path.join(os.path.abspath(base_dir), "manifest.json")
        dest_mf = os.path.join(data_pkg_dir, "manifest.json")
        if dry_run or not os.path.isfile(src_mf):
            return src_mf
        try:
            os.makedirs(data_pkg_dir, mode=0o755, exist_ok=True)
            shutil.copy2(src_mf, dest_mf)
            os.chmod(dest_mf, 0o644)
            return dest_mf
        except OSError:
            return src_mf
