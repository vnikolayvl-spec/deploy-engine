"""
Тесты мультиплатформенного индекса репозитория (schema v2) и выбора Cython abi3 артефактов.
"""
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ENGINE_FILES = str(Path(__file__).resolve().parents[1] / "files")
if ENGINE_FILES not in sys.path:
    sys.path.insert(0, ENGINE_FILES)

from lib.repo.platform_target import PlatformTarget
from lib.repo.repo_index_builder import RepoIndexBuilder
from lib.repo.repo_registry_bridge import RepoRegistryBridge


def _make_depkg(dest_file: Path, pkg_name: str, version: str, build_meta: dict | None = None) -> None:
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        pkg_dir = Path(tmp) / pkg_name
        (pkg_dir / "files").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "files" / "main.py").write_text("print('ok')\n", encoding="utf-8")
        mf = {
            "units": {"main": {"type": "file", "src": "files/main.py", "dest": f"/opt/{pkg_name}/main.py"}},
            "packages": {
                pkg_name: {
                    "version": version,
                    "desc": f"Тестовый пакет {pkg_name}",
                    "include": ["main"],
                }
            },
        }
        if build_meta:
            mf["build"] = build_meta
        (pkg_dir / "manifest.json").write_text(json.dumps(mf, ensure_ascii=False, indent=2), encoding="utf-8")
        with tarfile.open(dest_file, "w:gz") as tf:
            tf.add(pkg_dir, arcname=pkg_name)


class TestPlatformAbi3(unittest.TestCase):
    """Проверяет нормализацию целей, сборку schema v2 index.json и выбор abi3/pure кандидатов."""

    def test_platform_target_normalization_and_ranking(self) -> None:
        self.assertEqual(PlatformTarget.normalize_target("linux_amd64"), "linux-x86_64")
        self.assertEqual(PlatformTarget.normalize_target("linux-aarch64"), "linux-arm64")
        self.assertEqual(PlatformTarget.normalize_target("macos-arm64"), "darwin-arm64")
        self.assertEqual(PlatformTarget.normalize_target(""), "any")

        self.assertEqual(PlatformTarget.infer_from_filename("setup-base-4.0.0-linux-x86_64-abi3.depkg"), ("linux-x86_64", "abi3"))
        self.assertEqual(PlatformTarget.infer_from_filename("ssh-profile-2.0.0-darwin-universal2-abi3.depkg"), ("darwin-universal2", "abi3"))
        self.assertEqual(PlatformTarget.infer_from_filename("setup-base-4.0.0.depkg"), ("any", "pure"))

        # Приоритет: точный abi3 (3) > universal2 (2) > pure any (1) > несовместимый (0)
        self.assertEqual(PlatformTarget.match_rank("linux-x86_64", "linux-x86_64", "abi3", "3.10", (3, 11)), 3)
        self.assertEqual(PlatformTarget.match_rank("darwin-universal2", "darwin-arm64", "abi3", "3.10", (3, 11)), 2)
        self.assertEqual(PlatformTarget.match_rank("any", "darwin-arm64", "pure", "", (3, 9)), 1)
        self.assertEqual(PlatformTarget.match_rank("linux-arm64", "linux-x86_64", "abi3", "3.10", (3, 11)), 0)
        # Несовместимая версия Python для abi3
        self.assertEqual(PlatformTarget.match_rank("linux-x86_64", "linux-x86_64", "abi3", "3.10", (3, 9)), 0)

    def test_multiplatform_index_and_host_selection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist-repo"
            core = dist / "core"
            core.mkdir(parents=True, exist_ok=True)
            (core / "category.json").write_text(json.dumps({"name": "core", "title": "Ядро", "order": 10}), encoding="utf-8")

            _make_depkg(
                core / "demo-4.1.0-linux-x86_64-abi3.depkg",
                "demo",
                "4.1.0",
                {"target": "linux-x86_64", "abi": "abi3", "python_min": "3.10"},
            )
            _make_depkg(
                core / "demo-4.1.0-linux-arm64-abi3.depkg",
                "demo",
                "4.1.0",
                {"target": "linux-arm64", "abi": "abi3", "python_min": "3.10"},
            )
            _make_depkg(
                core / "demo-4.1.0-darwin-universal2-abi3.depkg",
                "demo",
                "4.1.0",
                {"target": "darwin-universal2", "abi": "abi3", "python_min": "3.10"},
            )
            _make_depkg(core / "demo-4.1.0.depkg", "demo", "4.1.0")

            built = RepoIndexBuilder.build_index(str(dist))
            idx = built["index"]
            self.assertEqual(idx["schema_version"], 2)
            entries = idx["packages"]["demo"]
            self.assertEqual(len(entries), 4)
            targets = {e["target"]: e["abi"] for e in entries}
            self.assertEqual(targets["linux-x86_64"], "abi3")
            self.assertEqual(targets["linux-arm64"], "abi3")
            self.assertEqual(targets["darwin-universal2"], "abi3")
            self.assertEqual(targets["any"], "pure")

            repos = [{"name": "official", "type": "local", "path": str(dist), "priority": 100, "enabled": True}]
            loader = lambda _name: idx

            best_x64, _, _ = RepoRegistryBridge.collect_candidates(repos, loader, host_target="linux-x86_64", host_py=(3, 11))
            self.assertEqual(best_x64["demo"]["repo_entry"]["filename"], "demo-4.1.0-linux-x86_64-abi3.depkg")

            best_arm, _, _ = RepoRegistryBridge.collect_candidates(repos, loader, host_target="linux-arm64", host_py=(3, 12))
            self.assertEqual(best_arm["demo"]["repo_entry"]["filename"], "demo-4.1.0-linux-arm64-abi3.depkg")

            best_mac, _, _ = RepoRegistryBridge.collect_candidates(repos, loader, host_target="darwin-arm64", host_py=(3, 11))
            self.assertEqual(best_mac["demo"]["repo_entry"]["filename"], "demo-4.1.0-darwin-universal2-abi3.depkg")

            # На старом Python 3.9 abi3 (>=3.10) отклоняется, выбирается pure-Python fallback
            best_py39, _, _ = RepoRegistryBridge.collect_candidates(repos, loader, host_target="linux-x86_64", host_py=(3, 9))
            self.assertEqual(best_py39["demo"]["repo_entry"]["filename"], "demo-4.1.0.depkg")

    def test_engine_version_sync_and_manifest_unit(self) -> None:
        from lib.core.version_utils import DEFAULT_ENGINE_VERSION, get_engine_version

        engine_root = Path(__file__).resolve().parents[1]
        version_txt = (engine_root / "VERSION.txt").read_text(encoding="utf-8").strip()
        manifest = json.loads((engine_root / "manifest.json").read_text(encoding="utf-8"))
        pkg_meta = manifest["packages"]["deploy-engine"]
        self.assertEqual(pkg_meta["version"], version_txt)
        self.assertEqual(DEFAULT_ENGINE_VERSION, version_txt)
        self.assertEqual(get_engine_version(), version_txt)
        self.assertIn("VERSION.txt", pkg_meta["include"])
        self.assertEqual(manifest["units"]["VERSION.txt"]["dest"], "/opt/de_deploy-engine/VERSION.txt")


if __name__ == "__main__":
    unittest.main()
