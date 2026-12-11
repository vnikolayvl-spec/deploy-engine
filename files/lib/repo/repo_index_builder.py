"""
Генератор статического индекса репозитория (index.json) для команды `deploy-engine repo build`.
Поддерживает рекурсивный обход подпапок категорий (с чтением category.json), схемы публикации
А (относительные URL + единый тег) и Б (тег на версию / базовый URL) и поле `patches: []`.
"""
import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from lib.core.deploy_engine_error import DeployEngineError
from lib.core.version_utils import parse_semver
from lib.discovery.archive_package_loader import ArchivePackageLoader
from lib.discovery.category_manifest_parser import CategoryManifestParser
from lib.discovery.manifest_parser import ManifestParser
from lib.repo.platform_target import PlatformTarget


class RepoIndexBuilder:
    """Рекурсивно сканирует каталог архивов .depkg/.tar.gz и category.json, формируя index.json с SHA-256."""

    @staticmethod
    def compute_file_sha256(filepath: str) -> str:
        """Вычисляет SHA-256 файла."""
        h = hashlib.sha256()
        with open(filepath, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _normalize_rel_dir(abs_root: str, current_dir: str) -> str:
        rel = os.path.relpath(current_dir, abs_root).replace("\\", "/")
        return "" if rel in (".", "") else rel.strip("/")

    @staticmethod
    def _serialize_category(cat_info: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "name": str(cat_info.get("name") or ""),
            "title": str(cat_info.get("title") or cat_info.get("name") or ""),
            "desc": str(cat_info.get("desc") or cat_info.get("description") or ""),
            "order": int(cat_info.get("order", 100)),
            "active": bool(cat_info.get("active", True)),
            "platforms": list(cat_info.get("platforms") or []),
        }

    @classmethod
    def _ensure_category_chain(
        cls,
        categories_map: Dict[str, Dict[str, Any]],
        rel_dir: str,
        abs_root: str,
        cat_parser: CategoryManifestParser,
    ) -> None:
        """Регистрирует саму подпапку и всех её родителей в categories_map (с чтением category.json)."""
        if not rel_dir:
            return
        parts = [p for p in rel_dir.split("/") if p]
        for idx in range(len(parts)):
            sub_rel = "/".join(parts[: idx + 1])
            if sub_rel in categories_map:
                continue
            abs_sub = os.path.join(abs_root, *parts[: idx + 1])
            cat_file = os.path.join(abs_sub, "category.json")
            if os.path.isfile(cat_file):
                parsed = cat_parser.parse_file(cat_file)
                categories_map[sub_rel] = cls._serialize_category(parsed)
            else:
                name = parts[idx]
                categories_map[sub_rel] = {
                    "name": name,
                    "title": name,
                    "desc": "",
                    "order": 100,
                    "active": True,
                    "platforms": [],
                }

    @classmethod
    def build_index(
        cls,
        packages_dir: str,
        output_path: Optional[str] = None,
        base_url: Optional[str] = None,
        github_tag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Рекурсивно строит и записывает index.json по всем .depkg/.tar.gz и category.json в packages_dir."""
        abs_dir = os.path.abspath(packages_dir)
        if not os.path.isdir(abs_dir):
            raise DeployEngineError(f"Каталог для генерации индекса не найден: {abs_dir}")

        parser = ManifestParser()
        cat_parser = CategoryManifestParser()
        packages_map: Dict[str, List[Dict[str, Any]]] = {}
        categories_map: Dict[str, Dict[str, Any]] = {}

        for cur_root, dirs, files in os.walk(abs_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith((".", "_")))
            rel_dir = cls._normalize_rel_dir(abs_dir, cur_root)

            if rel_dir and "category.json" in files:
                cls._ensure_category_chain(categories_map, rel_dir, abs_dir, cat_parser)

            for fname in sorted(files):
                full_path = os.path.join(cur_root, fname)
                if not os.path.isfile(full_path) or not ArchivePackageLoader.is_archive_filename(fname):
                    continue
                parsed = ArchivePackageLoader.read_manifest(full_path, parser)
                if not parsed:
                    continue

                if rel_dir:
                    cls._ensure_category_chain(categories_map, rel_dir, abs_dir, cat_parser)

                sha256 = cls.compute_file_sha256(full_path)
                size = os.path.getsize(full_path)
                rel_url = f"{rel_dir}/{fname}" if rel_dir else fname
                url_val = f"{base_url.rstrip('/')}/{rel_url}" if base_url else rel_url

                sub_pkgs = list(parsed.get("packages", {}).values()) if parsed.get("is_multi_package") else [parsed]
                for pkg in sub_pkgs:
                    if pkg.get("is_alias"):
                        continue
                    name = str(pkg.get("name") or "").strip()
                    if not name:
                        continue
                    version = str(pkg.get("version") or "1.0.0").strip()
                    explicit_cat = str(pkg.get("category") or "").strip().strip("/")
                    category_val = rel_dir or explicit_cat
                    if category_val and category_val not in categories_map:
                        cls._ensure_category_chain(categories_map, category_val, abs_dir, cat_parser)

                    build_meta = pkg.get("build") if isinstance(pkg.get("build"), dict) else {}
                    fn_target, fn_abi = PlatformTarget.infer_from_filename(fname)
                    target_val = PlatformTarget.normalize_target(build_meta.get("target") or fn_target)
                    abi_val = str(build_meta.get("abi") or fn_abi or "pure").strip().lower()
                    py_min_val = str(build_meta.get("python_min") or "").strip()

                    entry: Dict[str, Any] = {
                        "version": version,
                        "filename": fname,
                        "url": url_val,
                        "asset_name": fname,
                        "category": category_val,
                        "target": target_val,
                        "abi": abi_val,
                        "python_min": py_min_val,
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

        for versions in packages_map.values():
            versions.sort(
                key=lambda item: (parse_semver(item.get("version", "0.0.0")), str(item.get("target") or "any")),
                reverse=True,
            )

        index_data: Dict[str, Any] = {
            "schema_version": 2,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "categories": categories_map,
            "packages": packages_map,
        }

        target_out = os.path.abspath(output_path) if output_path else os.path.join(abs_dir, "index.json")
        os.makedirs(os.path.dirname(target_out), exist_ok=True)
        tmp = f"{target_out}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(index_data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, target_out)
        return {
            "output_path": target_out,
            "package_count": len(packages_map),
            "category_count": len(categories_map),
            "index": index_data,
        }
