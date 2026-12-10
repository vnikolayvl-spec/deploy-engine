"""
Расчётчик детерминированных SHA-256 хэшей по юнитам пакета (unit_hashes) для state.json.
Служит фундаментом для инкрементальных патчей (.depatch) и выборочного обновления изменённых юнитов.
"""
import hashlib
import json
import os
from typing import Any, Dict


class UnitHashCalculator:
    """Вычисляет детерминированные SHA-256 хэши для каждого юнита пакета."""

    IGNORED_NAMES = {"__pycache__", ".DS_Store", ".pytest_cache"}

    @classmethod
    def _hash_file(cls, hasher, filepath: str, rel_label: str) -> None:
        hasher.update(f"F:{rel_label}\n".encode("utf-8"))
        try:
            with open(filepath, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    hasher.update(chunk)
        except OSError:
            hasher.update(b"<unreadable>")

    @classmethod
    def hash_path(cls, path: str) -> str:
        """Вычисляет SHA-256 файла или рекурсивного содержимого каталога."""
        h = hashlib.sha256()
        if os.path.isfile(path):
            cls._hash_file(h, path, os.path.basename(path))
            return h.hexdigest()
        if os.path.isdir(path):
            abs_root = os.path.abspath(path)
            for cur_dir, subdirs, filenames in os.walk(abs_root, topdown=True):
                subdirs[:] = sorted(d for d in subdirs if d not in cls.IGNORED_NAMES)
                for fname in sorted(filenames):
                    if fname in cls.IGNORED_NAMES or fname.endswith(".pyc"):
                        continue
                    full_p = os.path.join(cur_dir, fname)
                    rel_p = os.path.relpath(full_p, abs_root).replace(os.sep, "/")
                    cls._hash_file(h, full_p, rel_p)
            return h.hexdigest()
        h.update(f"MISSING:{path}".encode("utf-8"))
        return h.hexdigest()

    @classmethod
    def compute_package_unit_hashes(cls, pkg: Dict[str, Any], base_dir: str, path_resolver) -> Dict[str, str]:
        """Возвращает словарь {unit_name: sha256} для всех юнитов пакета."""
        canonical_name = str(pkg.get("name") or "")
        result: Dict[str, str] = {}
        for unit_name, unit_spec in sorted((pkg.get("units") or {}).items()):
            try:
                src_path, _, _, u_type = path_resolver.resolve(canonical_name, unit_name, unit_spec, base_dir)
                if u_type == "symlink" or not src_path or not os.path.exists(src_path):
                    spec_blob = json.dumps(unit_spec or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
                    result[unit_name] = hashlib.sha256(spec_blob).hexdigest()
                else:
                    result[unit_name] = cls.hash_path(src_path)
            except Exception:
                spec_blob = json.dumps(unit_spec or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
                result[unit_name] = hashlib.sha256(spec_blob).hexdigest()
        return result
