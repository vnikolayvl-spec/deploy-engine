"""
Мост интеграции кэшированных репозиториев с PackageRegistry:
- разрешает конфликты версий между несколькими источниками по SemVer и priority;
- восстанавливает папочную иерархию категорий (categories из index.json -> repo/<имя>/<категория>);
- регистрирует алиасы <pkg> и <категория>/<pkg>.
"""
from typing import Any, Callable, Dict, List, Optional, Tuple

from lib.core.version_utils import parse_semver
from lib.repo.platform_target import PlatformTarget


class RepoRegistryBridge:
    """Объединяет индексы подключённых репозиториев и регистрирует их категории и пакеты в PackageRegistry."""

    @staticmethod
    def collect_candidates(
        repos: List[Dict[str, Any]],
        load_index_fn: Callable[[str], Optional[Dict[str, Any]]],
        host_target: Optional[str] = None,
        host_py: Optional[Tuple[int, int]] = None,
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        """
        Возвращает:
        - best_by_name: лучший совместимый кандидат (макс. SemVer, ранг платформы target/abi3, priority);
        - by_repo_pkg: все совместимые кандидаты под явным ключом '<repo>/<pkg>';
        - folders_meta: словарь метаданных папок 'repo/<repo>[/<category>]' для PackageRegistry.
        """
        eff_target = PlatformTarget.normalize_target(host_target or PlatformTarget.detect_host_target())
        best_by_name: Dict[str, Tuple[Tuple, int, int, Dict[str, Any]]] = {}
        by_repo_pkg: Dict[str, Dict[str, Any]] = {}
        folders_meta: Dict[str, Dict[str, Any]] = {}

        for repo in repos:
            if not repo.get("enabled", True):
                continue
            r_name = repo["name"]
            prio = int(repo.get("priority", 100))
            idx_data = load_index_fn(r_name)
            if not idx_data:
                continue

            repo_root_folder = f"repo/{r_name}"
            folders_meta.setdefault(
                repo_root_folder,
                {
                    "name": r_name,
                    "title": r_name,
                    "desc": f"Репозиторий {r_name} ({repo.get('type', 'http')})",
                    "order": max(1, 200 - prio),
                    "active": True,
                    "platforms": [],
                },
            )

            raw_categories = idx_data.get("categories") or {}
            if isinstance(raw_categories, dict):
                for raw_cat_path, cat_meta in raw_categories.items():
                    cat_norm = str(raw_cat_path or "").strip().strip("/")
                    if not cat_norm or not isinstance(cat_meta, dict):
                        continue
                    folder_key = f"{repo_root_folder}/{cat_norm}"
                    folders_meta[folder_key] = {
                        "name": str(cat_meta.get("name") or cat_norm.split("/")[-1]),
                        "title": str(cat_meta.get("title") or cat_meta.get("name") or cat_norm.split("/")[-1]),
                        "desc": str(cat_meta.get("desc") or cat_meta.get("description") or ""),
                        "order": int(cat_meta.get("order", 100)),
                        "active": bool(cat_meta.get("active", True)),
                        "platforms": list(cat_meta.get("platforms") or []),
                    }

            for pkg_name, entries in (idx_data.get("packages") or {}).items():
                if not isinstance(entries, list) or not entries:
                    continue
                compatible = []
                for raw_entry in entries:
                    if not isinstance(raw_entry, dict):
                        continue
                    rank = PlatformTarget.match_rank(
                        raw_entry.get("target"),
                        host_target=eff_target,
                        entry_abi=str(raw_entry.get("abi") or "pure"),
                        python_min=raw_entry.get("python_min"),
                        host_py=host_py,
                    )
                    if rank > 0:
                        compatible.append((parse_semver(raw_entry.get("version", "0.0.0")), rank, raw_entry))
                if not compatible:
                    continue
                compatible.sort(key=lambda item: (item[0], item[1]), reverse=True)
                ver_tuple, top_rank, top_raw = compatible[0]
                top = dict(top_raw)
                category = str(top.get("category") or "").strip().strip("/")
                folder_path = f"{repo_root_folder}/{category}" if category else repo_root_folder

                pkg_meta = {
                    "type": "package",
                    "name": pkg_name,
                    "version": str(top.get("version", "1.0.0")),
                    "min_engine_version": str(top.get("min_engine_version") or ""),
                    "desc": str(top.get("summary") or ""),
                    "description": str(top.get("summary") or ""),
                    "platforms": list(top.get("platforms") or []),
                    "requires": list(top.get("requires") or []),
                    "category": category,
                    "target": str(top.get("target") or "any"),
                    "abi": str(top.get("abi") or "pure"),
                    "units": {},
                    "active": True,
                    "is_remote_repo": True,
                    "is_archive": True,
                    "repo_name": r_name,
                    "repo_config": dict(repo),
                    "repo_entry": top,
                    "source_type": f"repo:{r_name}",
                    "folder_path": folder_path,
                }
                by_repo_pkg[f"{r_name}/{pkg_name}"] = pkg_meta
                prev = best_by_name.get(pkg_name)
                if prev is None or (ver_tuple, top_rank, prio) > (prev[0], prev[1], prev[2]):
                    best_by_name[pkg_name] = (ver_tuple, top_rank, prio, pkg_meta)

        used_folders = set()
        for pkg_meta in by_repo_pkg.values():
            parts = [p for p in str(pkg_meta.get("folder_path") or "").split("/") if p]
            for idx in range(len(parts)):
                used_folders.add("/".join(parts[: idx + 1]))
        folders_meta = {k: v for k, v in folders_meta.items() if k in used_folders}
        return {k: v[3] for k, v in best_by_name.items()}, by_repo_pkg, folders_meta

    @classmethod
    def register_into_registry(
        cls,
        repos: List[Dict[str, Any]],
        load_index_fn: Callable[[str], Optional[Dict[str, Any]]],
        registry,
        host_target: Optional[str] = None,
        host_py: Optional[Tuple[int, int]] = None,
    ) -> int:
        """Регистрирует папки категорий и совместимые пакеты удалённых репозиториев в PackageRegistry."""
        best_by_name, by_repo_pkg, folders_meta = cls.collect_candidates(
            repos, load_index_fn, host_target=host_target, host_py=host_py
        )

        if folders_meta and "repo" not in registry.folders:
            registry.register_folder(
                "repo",
                {"name": "repo", "title": "Репозитории", "desc": "Подключённые удалённые репозитории пакетов", "order": 150},
            )
        for folder_path in sorted(folders_meta.keys()):
            if folder_path not in registry.folders:
                registry.register_folder(folder_path, folders_meta[folder_path])

        added = 0
        for full_key, pkg_meta in by_repo_pkg.items():
            repo_name = pkg_meta["repo_name"]
            pkg_name = pkg_meta["name"]
            category = pkg_meta.get("category") or ""
            if full_key in registry.packages:
                continue

            is_best = best_by_name.get(pkg_name, {}).get("repo_name") == repo_name
            existing_local = registry.get(pkg_name) if registry.has(pkg_name) else None
            local_newer_or_eq = bool(
                existing_local
                and not existing_local.get("is_remote_repo")
                and parse_semver(existing_local.get("version", "0.0.0")) >= parse_semver(pkg_meta["version"])
            )
            extra_aliases: List[str] = []
            if category:
                repo_cat_alias = f"{repo_name}/{category}/{pkg_name}"
                if not registry.has(repo_cat_alias):
                    extra_aliases.append(repo_cat_alias)

            if not is_best or local_newer_or_eq:
                registry.packages[full_key] = pkg_meta
                registry.resolver.register_package(full_key, full_key, aliases=extra_aliases)
            else:
                aliases = [pkg_name, *extra_aliases]
                if category and not registry.has(f"{category}/{pkg_name}"):
                    aliases.append(f"{category}/{pkg_name}")
                registry.register(pkg_meta, full_key, aliases=aliases)
            added += 1
        return added
