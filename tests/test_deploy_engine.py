import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "files"))

from lib.engine import Engine


class TestDeployEngineCore(unittest.TestCase):
    """Тесты ядра оркестрации с использованием абстрактных тестовых манифестов."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="de_core_test_")
        self.engine = Engine()

        self.manifest_path = os.path.join(self.test_dir, "manifest.json")
        sample_manifest = {
            "packages": {
                "base-core": {
                    "desc": "Базовый системный сервис ядра",
                    "sys_packages": ["curl", "jq", "tmux"],
                    "include": ["deploy.env", "service.sh", "files"]
                },
                "worker-service": {
                    "desc": "Автономный фоновый обработчик",
                    "requires": ["base-core"],
                    "include": ["worker.sh", "worker.service"]
                },
                "bundle-meta": {
                    "desc": "Мета-пакет объединения сервисов",
                    "requires": ["base-core", "worker-service"],
                    "include": []
                }
            },
            "units": {
                "deploy.env": {"type": "env", "desc": "Шаблон переменных окружения"},
                "service.sh": {"type": "script", "desc": "Системный исполняемый скрипт"},
                "files": {"type": "file", "desc": "Файлы приложения"},
                "worker.sh": {"type": "script", "desc": "Скрипт воркера"},
                "worker.service": {"type": "unit", "desc": "Служба systemd"}
            }
        }
        with open(self.manifest_path, "w", encoding="utf-8") as f:
            json.dump(sample_manifest, f, indent=2)

        self.engine.load_manifest_recursive(self.manifest_path)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_abstract_packages_loaded(self):
        self.assertIn("base-core", self.engine.packages)
        self.assertIn("worker-service", self.engine.packages)
        self.assertIn("bundle-meta", self.engine.packages)

    def test_engine_units_property_compatibility(self):
        units = self.engine.units
        self.assertIsInstance(units, dict)
        self.assertIn("service.sh", units)
        self.assertIn("base-core:service.sh", units)
        self.assertIn("deploy.env", units)

    def test_load_default_manifests_alias(self):
        res = self.engine.load_default_manifests()
        self.assertIsInstance(res, int)

    def test_default_unit_paths_resolution(self):
        """Проверка путей по умолчанию для script, env, unit и file ('files')."""
        self.engine.files_to_deploy.clear()
        self.engine.resolve_dependencies("base-core")

        _, dest_script, mode_s, type_s = self.engine.get_paths_and_modes("base-core:service.sh")
        self.assertEqual(type_s, "script")
        self.assertEqual(mode_s, 0o755)
        self.assertEqual(dest_script, "/usr/local/bin/service.sh")

        _, dest_env, mode_e, type_e = self.engine.get_paths_and_modes("base-core:deploy.env")
        self.assertEqual(type_e, "env")
        self.assertEqual(mode_e, 0o600)
        self.assertEqual(dest_env, "/etc/default/de_base-core/base-core.env")

        _, dest_files, mode_f, type_f = self.engine.get_paths_and_modes("base-core:files")
        self.assertEqual(type_f, "file")
        self.assertEqual(mode_f, 0o644)
        self.assertEqual(dest_files, "/opt/de_base-core/files")

        _, dest_unit, _, type_u = self.engine.get_paths_and_modes("worker-service:worker.service")
        self.assertEqual(type_u, "unit")
        self.assertEqual(dest_unit, "/etc/systemd/system/worker.service")

    def test_sys_packages_collection(self):
        self.engine.reset_queue()
        self.engine.resolve_dependencies("base-core")
        self.assertIn("curl", self.engine.sys_packages_to_install)

    def test_dependency_chain_and_meta_bundle(self):
        self.engine.reset_queue()
        self.engine.resolve_dependencies("bundle-meta")
        self.assertIn("base-core:service.sh", self.engine.files_to_deploy)
        self.assertIn("worker-service:worker.sh", self.engine.files_to_deploy)


if __name__ == "__main__":
    unittest.main()
