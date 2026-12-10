"""
Вспомогательный оркестратор staging-распаковки архивов/репозиторных пакетов,
сохранения копии manifest.json и расчёта unit_hashes при установке.
"""
import os
import shutil
import tempfile
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Tuple

from lib.discovery.archive_package_loader import ArchivePackageLoader
from lib.state.unit_hash_calculator import UnitHashCalculator


class PackageStagingHelper:
    """Подготавливает .depkg / .tar.gz / remote-repo пакеты во временный staging-каталог на время транзакции."""

    @staticmethod
    def resolve_direct_archive_targets(engine, targets: List[str]) -> List[str]:
        """Подгружает прямые пути к архивам .depkg/.tar.gz в реестр и разворачивает их в имена пакетов."""
        resolved: List[str] = []
        for target in targets:
            if ArchivePackageLoader.is_archive_filename(target) and os.path.isfile(target):
                engine.load_manifest_recursive(target)
                resolved.extend(engine.infer_targets_from_manifest(target) or [target])
            else:
                resolved.append(target)
        return resolved

    @classmethod
    @contextmanager
    def stage_packages(cls, engine, ordered_packages: List[str]) -> Iterator[None]:
        """
        Для всех архивных и удалённых пакетов из ordered_packages:
        1. При необходимости скачивает .depkg из репозитория с проверкой SHA-256.
        2. Безопасно распаковывает во временный staging-каталог.
        3. Подставляет распакованный base_dir и полные метаданные манифеста на время установки.
        4. По завершении (или ошибке) восстанавливает исходные поля и удаляет staging-каталоги.
        """
        temp_dirs: List[str] = []
        backups: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        try:
            for pkg_key in ordered_packages:
                if not engine.registry.has(pkg_key):
                    continue
                pkg = engine.registry.get(pkg_key)
                if not pkg.get("is_archive") and not pkg.get("is_remote_repo"):
                    continue

                orig_snapshot = dict(pkg)
                archive_path = pkg.get("archive_path") or ""
                if pkg.get("is_remote_repo"):
                    archive_path = engine.repo_manager.ensure_package_archive(pkg, log_fn=engine.context.log)
                    parsed = ArchivePackageLoader.read_manifest(archive_path, engine.registry.parser)
                    if parsed:
                        sub = (
                            parsed.get("packages", {}).get(pkg["name"])
                            if parsed.get("is_multi_package")
                            else parsed
                        )
                        if isinstance(sub, dict):
                            for k, v in sub.items():
                                if k not in ("namespace", "folder_path", "repo_name", "repo_config", "repo_entry", "source_type", "is_remote_repo"):
                                    pkg[k] = v
                    pkg["archive_path"] = archive_path

                if archive_path and os.path.isfile(archive_path):
                    stage_root = tempfile.mkdtemp(prefix="de_stage_")
                    temp_dirs.append(stage_root)
                    extracted_base = ArchivePackageLoader.safe_extract(
                        archive_path,
                        stage_root,
                        archive_prefix=str(pkg.get("archive_prefix") or ""),
                    )
                    pkg["base_dir"] = extracted_base
                    pkg["manifest_path"] = os.path.join(extracted_base, "manifest.json")
                    backups.append((pkg, orig_snapshot))
            yield
        finally:
            for pkg, snap in backups:
                pkg.clear()
                pkg.update(snap)
            for td in temp_dirs:
                shutil.rmtree(td, ignore_errors=True)

    @staticmethod
    def finalize_state_metadata(
        engine,
        pkg: Dict[str, Any],
        base_dir: str,
        data_pkg_dir: str,
    ) -> Tuple[str, Dict[str, str], str]:
        """
        Возвращает (persisted_manifest_path, unit_hashes, source_label) для сохранения в state.json.
        Для архивов/репозиториев обязательно сохраняет снимок manifest.json в data_pkg_dir.
        """
        unit_hashes = UnitHashCalculator.compute_package_unit_hashes(pkg, base_dir, engine.path_resolver)
        source_label = str(pkg.get("source_type") or "local-dir")
        if pkg.get("is_archive") or pkg.get("is_remote_repo"):
            mf_path = ArchivePackageLoader.persist_manifest_snapshot(
                base_dir, data_pkg_dir, dry_run=engine.context.dry_run
            )
        else:
            mf_path = pkg.get("manifest_path") or os.path.join(base_dir, "manifest.json")
        return mf_path, unit_hashes, source_label
