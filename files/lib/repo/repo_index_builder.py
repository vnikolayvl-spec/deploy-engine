"""
Генератор статического индекса репозитория (index.json) для команды `deploy-engine repo build`.
Поддерживает схемы публикации А (относительные URL + единый тег) и Б (тег на версию / базовый URL)
и резервирует поле `patches: []` для инкрементальных патчей .depatch.
"""
import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from lib.core.deploy_engine_error import DeployEngineError
from lib.core.version_utils import parse_semver
from lib.discovery.archive_package_loader import ArchivePackageLoader
from lib.discovery.manifest_parser import ManifestParser


class RepoIndexBuilder:
    """Сканирует каталог архивов .depkg/.tar.gz и формирует статический index.json с контрольными суммами SHA-256."""

    @staticmethod
    def compute_file_sha256(filepath: str) -> str:
        """Вычисляет SHA-256 файла."""
        h = hashlib.sha256()
        with open(filepath, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @classmethod
    def build_index(
        cls,
        packages_dir: str,
        output_path: Optional[str] = None,
        base_url: Optional[str] = None,
        github_tag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Строит и записывает index.json по всем .depkg и .tar.gz пакетам в packages_dir."""
        abs_dir = os.path.abspath(packages_dir)
        if not os.path.isdir(abs_dir):
            raise DeployEngineError(f"Каталог для генерации индекса не найден: {abs_dir}")

        parser = ManifestParser()
        packages_map: Dict[str, List[Dict[str, Any]]] = {}

        for fname in sorted(os.listdir(abs_dir)):
            full_path = os.path.join(abs_dir, fname)
            if not os.path.isfile(full_path) or not ArchivePackageLoader.is_archive_filename(fname):
                continue
            parsed = ArchivePackageLoader.read_manifest(full_path, parser)
            if not parsed:
                continue

            sha256 = cls.compute_file_sha256(full_path)
            size = os.path.getsize(full_path)
            url_val = f"{base_url.rstrip('/')}/{fname}" if base_url else fname

            sub_pkgs = list(parsed.get("packages", {}).values()) if parsed.get("is_multi_package") else [parsed]
            for pkg in sub_pkgs:
                if pkg.get("is_alias"):
                    continue
                name = str(pkg.get("name") or "").strip()
                if not name:
                    continue
                version = str(pkg.get("version") or "1.0.0").strip()
                entry: Dict[str, Any] = {
                    "version": version,
                    "filename": fname,
                    "url": url_val,
                    "asset_name": fname,
                    "sha256": sha256,
                    "size": size,
                    "sig": None,
                    "summary": str(pkg.get("desc") or pkg.get("description") or "").strip(),
                    "platforms": list(pkg.get("platforms") or []),
                    "requires": list(pkg.get("requires") or []),
                    "min_engine_version": str(pkg.get("min_engine_version") or ""),
                    "patches": [],
                }
                if github_tag:
                    entry["github_tag"] = github_tag
                packages_map.setdefault(name, []).append(entry)

        for name, versions in packages_map.items():
            versions.sort(key=lambda item: parse_semver(item.get("version", "0.0.0")), reverse=True)

        index_data: Dict[str, Any] = {
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "packages": packages_map,
        }

        target_out = os.path.abspath(output_path) if output_path else os.path.join(abs_dir, "index.json")
        os.makedirs(os.path.dirname(target_out), exist_ok=True)
        tmp = f"{target_out}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(index_data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, target_out)
        return {"output_path": target_out, "package_count": len(packages_map), "index": index_data}
