"""
Тесты Deploy Engine v4.6.0: единая шина событий Event Bus, мягкие зависимости, wildcard, CLI и LIFO-откат.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "files")))

from lib.core.deploy_engine_error import DeployEngineError
from lib.core.engine import Engine
from lib.core.execution_context import ExecutionContext
from lib.events.event_cli import EventCliHandler


class TestV46EventBus(unittest.TestCase):
    """Проверяет единую шину событий, порядок мягких зависимостей, wildcard, изоляцию и динамический CLI."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="de_v46_ev_")
        self.repo_dir = os.path.join(self.tmp, "repo")
        self.sb_dir = os.path.join(self.tmp, "sandbox")
        self.log_file = os.path.join(self.tmp, "events.log")
        os.makedirs(self.repo_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_engine(self) -> Engine:
        ctx = ExecutionContext(sandbox=True, sandbox_os="debian", sandbox_dir=self.sb_dir, non_interactive=True)
        return Engine(ctx)

    def _create_pkg(self, name: str, manifest: dict) -> None:
        pkg_dir = os.path.join(self.repo_dir, name)
        os.makedirs(pkg_dir, exist_ok=True)
        with open(os.path.join(pkg_dir, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=2)

    def _read_log(self) -> list:
        if not os.path.isfile(self.log_file):
            return []
        with open(self.log_file, "r", encoding="utf-8") as fh:
            return [line.strip() for line in fh if line.strip()]

    def test_soft_dependency_order_dyndns_before_certs(self):
        """setup-dyndns установлен РАНЬШЕ setup-certs: при установке setup-certs и emit certs.renewed оба хука срабатывают."""
        self._create_pkg(
            "setup-dyndns",
            {
                "name": "setup-dyndns",
                "version": "1.0.0",
                "events": {
                    "subscriptions": [
                        {
                            "id": "init-on-certs",
                            "event": "pkg.installed:setup-certs",
                            "command": f"echo \"INIT:$DE_EVENT_TOPIC:$DE_EVENT_SOURCE\" >> {self.log_file}",
                            "priority": 10,
                        },
                        {
                            "id": "sync-certs",
                            "event": "certs.renewed",
                            "command": f"echo \"RENEW:$DE_EVENT_TOPIC:$DE_EVENT_PAYLOAD\" >> {self.log_file}",
                            "priority": 20,
                        },
                    ]
                },
            },
        )
        self._create_pkg(
            "setup-certs",
            {
                "name": "setup-certs",
                "version": "1.0.0",
                "events": {"emits": ["certs.renewed"]},
            },
        )

        eng = self._make_engine()
        eng.discover_packages([self.repo_dir], force_rescan=True)

        # 1. Ставим setup-dyndns БЕЗ setup-certs
        eng.install_packages(["setup-dyndns"])
        self.assertEqual(self._read_log(), [])

        # 2. Позже ставим setup-certs -> автоматически срабатывает pkg.installed:setup-certs
        eng.install_packages(["setup-certs"])
        logs = self._read_log()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0], "INIT:pkg.installed:setup-certs:deploy-engine")

        # 3. setup-certs публикует certs.renewed -> срабатывает подписка setup-dyndns
        res = eng.event_bus.emit("certs.renewed", payload={"domain": "vpn.test"}, source="setup-certs")
        self.assertTrue(res["ok"])
        self.assertEqual(res["matched"], 1)
        logs = self._read_log()
        self.assertEqual(len(logs), 2)
        self.assertIn("RENEW:certs.renewed:", logs[1])
        self.assertIn("vpn.test", logs[1])

        # 4. При удалении setup-dyndns его подписки автоматически удаляются
        eng.uninstall_package("setup-dyndns")
        res_after = eng.event_bus.emit("certs.renewed", source="setup-certs")
        self.assertEqual(res_after["matched"], 0)

    def test_wildcard_priority_isolation_depth_and_rm_guard(self):
        eng = self._make_engine()
        # Проверка запрета rm при добавлении подписки
        with self.assertRaises(DeployEngineError):
            eng.event_bus.store.add_manual_subscription("vpn.*", "rm -rf /tmp/x", sub_id="bad")

        eng.event_bus.store.add_manual_subscription(
            "vpn.*", f"echo SECOND >> {self.log_file}", sub_id="s2", priority=50
        )
        eng.event_bus.store.add_manual_subscription(
            "vpn.awg.changed", f"echo FIRST >> {self.log_file}", sub_id="s1", priority=10
        )
        eng.event_bus.store.add_manual_subscription(
            "vpn.*", "exit 2", sub_id="broken", priority=30
        )

        # Ошибка подписчика broken (prio=30) не должна мешать s2 (prio=50)
        res = eng.event_bus.emit("vpn.awg.changed", source="setup-awg", strict=False)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["executed"]), 2)
        self.assertEqual(len(res["failed"]), 1)
        self.assertEqual(self._read_log(), ["FIRST", "SECOND"])

        # В strict-режиме ok=False
        res_strict = eng.event_bus.emit("vpn.awg.changed", source="setup-awg", strict=True)
        self.assertFalse(res_strict["ok"])

        # Защита от рекурсивных циклов (DE_EVENT_DEPTH >= 3)
        old_depth = os.environ.get("DE_EVENT_DEPTH")
        try:
            os.environ["DE_EVENT_DEPTH"] = "3"
            res_depth = eng.event_bus.emit("vpn.awg.changed", source="setup-awg")
            self.assertEqual(res_depth.get("skipped_reason"), "max_depth")
            self.assertEqual(res_depth["matched"], 0)
        finally:
            if old_depth is None:
                os.environ.pop("DE_EVENT_DEPTH", None)
            else:
                os.environ["DE_EVENT_DEPTH"] = old_depth

    def test_transaction_rollback_reverts_event_subscriptions(self):
        self._create_pkg(
            "failing-pkg",
            {
                "name": "failing-pkg",
                "version": "1.0.0",
                "events": {
                    "subscriptions": [{"id": "sub1", "event": "demo.ev", "command": "echo ok"}]
                },
                "post_install": "exit 1",
            },
        )
        eng = self._make_engine()
        eng.discover_packages([self.repo_dir], force_rescan=True)
        with self.assertRaises(DeployEngineError):
            eng.install_packages(["failing-pkg"])
        self.assertEqual(eng.event_bus.store.match_subscriptions(["demo.ev"]), [])

    def test_dynamic_cli_manual_preserved_on_sync_and_disable_sticky(self):
        self._create_pkg(
            "app-a",
            {
                "name": "app-a",
                "version": "1.0.0",
                "events": {
                    "subscriptions": [{"id": "on-x", "event": "x.ev", "command": f"echo MANIFEST >> {self.log_file}"}]
                },
            },
        )
        eng = self._make_engine()
        eng.discover_packages([self.repo_dir], force_rescan=True)
        eng.install_packages(["app-a"])

        base_args = argparse.Namespace(
            dry_run=False,
            json_output=False,
            event_data=None,
            event_source=None,
            event_strict=False,
            event_cmd=f"echo MANUAL >> {self.log_file}",
            event_id="admin-hook",
            event_pkg="manual",
            repo_priority=15,
            event_timeout=60,
            comment="custom",
            rescan=False,
        )
        EventCliHandler.handle_event(eng, ["subscribe", "x.ev"], base_args)
        EventCliHandler.handle_event(eng, ["disable", "app-a:on-x"], base_args)

        # sync не должен удалять ручную подписку и не должен включать вручную отключённую manifest-подписку
        EventCliHandler.handle_event(eng, ["sync"], base_args)
        res = eng.event_bus.emit("x.ev")
        self.assertEqual(res["matched"], 1)
        self.assertEqual(self._read_log(), ["MANUAL"])

        # После enable обе активны
        EventCliHandler.handle_event(eng, ["enable", "app-a:on-x"], base_args)
        self.assertEqual(len(eng.event_bus.store.match_subscriptions(["x.ev"])), 2)

        # unsubscribe удаляет ручную подписку
        EventCliHandler.handle_event(eng, ["unsubscribe", "manual:admin-hook"], base_args)
        self.assertEqual(len(eng.event_bus.store.match_subscriptions(["x.ev"])), 1)


if __name__ == "__main__":
    unittest.main()
