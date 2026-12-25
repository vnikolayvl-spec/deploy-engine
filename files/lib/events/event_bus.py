"""
Единая шина событий (Event Bus) Deploy Engine:
публикация событий, изоляция сбоев подписчиков, защита от рекурсивных циклов и синхронизация манифестов.
"""
import json
import os
import subprocess
from typing import Any, Dict, List, Optional

from lib.core.deploy_engine_error import DeployEngineError
from lib.core.execution_context import ExecutionContext
from lib.events.event_store import EventSubscriptionStore
from lib.lifecycle.hook_context import HookContext
from lib.lifecycle.hook_executor import HookExecutor
from lib.lifecycle.rm_guard_runner import RmGuardRunner


class EventBus:
    """Диспетчер единой шины событий пакетов и lifecycle-событий Deploy Engine."""

    MAX_EVENT_DEPTH = 3

    def __init__(
        self,
        context: Optional[ExecutionContext] = None,
        provider=None,
        store: Optional[EventSubscriptionStore] = None,
    ):
        self.context = context or ExecutionContext()
        self.provider = provider
        self.store = store or EventSubscriptionStore(provider=self.provider)

    def set_provider(self, provider) -> None:
        """Обновляет провайдер окружения в шине и хранилище подписок."""
        self.provider = provider
        self.store.provider = provider

    @staticmethod
    def _current_depth() -> int:
        raw = (os.environ.get("DE_EVENT_DEPTH") or "0").strip()
        try:
            return max(0, int(raw))
        except ValueError:
            return 0

    def _run_subscriber(
        self,
        sub: Dict[str, Any],
        topic: str,
        payload_json: str,
        source: str,
        next_depth: int,
        dry_run: bool,
    ) -> Dict[str, Any]:
        """Изолированно запускает команду одного подписчика с проверкой безопасности и таймаутом."""
        pkg = str(sub.get("package") or "manual")
        key = str(sub.get("key") or pkg)
        timeout = max(5, int(sub.get("timeout", 120)))
        hook_ctx = HookContext(pkg, provider=self.provider)
        rendered_cmd = hook_ctx.render(str(sub.get("command") or ""))

        if not HookExecutor.is_safe_shell_command(rendered_cmd, disallow_all_rm=True):
            msg = f"Заблокирована небезопасная команда с 'rm' в подписке {key}: {rendered_cmd}"
            self.context.log(f"🛑 {msg}")
            return {"key": key, "package": pkg, "ok": False, "exit_code": -1, "error": msg, "output": ""}

        if dry_run:
            self.context.log(f"🔎 [DRY-RUN][EVENT:{topic}] {key}: {rendered_cmd}")
            return {"key": key, "package": pkg, "ok": True, "status": "dry_run", "command": rendered_cmd, "output": ""}

        child_env = dict(self.provider.get_hook_env() if self.provider else os.environ)
        child_env["DE_EVENT_TOPIC"] = topic
        child_env["DE_EVENT_SOURCE"] = source
        child_env["DE_EVENT_PAYLOAD"] = payload_json
        child_env["DE_EVENT_DEPTH"] = str(next_depth)
        child_env["DE_EVENT_SUB_KEY"] = key

        self.context.log(f"📣 [EVENT:{topic}] Выполнение {key}: {rendered_cmd}")
        try:
            with RmGuardRunner.guard_env(child_env, pkg, log_fn=self.context.log) as guarded_env:
                proc = subprocess.run(
                    rendered_cmd,
                    shell=True,
                    env=guarded_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            output = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
            ok = proc.returncode == 0
            if not ok:
                self.context.log(f"❗ Подписчик {key} на '{topic}' завершился с кодом {proc.returncode}: {output[-400:]}")
            elif output:
                self.context.log_verbose(f"   [{key}] {output[-400:]}")
            return {
                "key": key,
                "package": pkg,
                "ok": ok,
                "exit_code": proc.returncode,
                "output": output[-4000:],
                "error": None if ok else f"код возврата {proc.returncode}",
            }
        except subprocess.TimeoutExpired:
            err = f"превышен таймаут ({timeout} с)"
            self.context.log(f"❗ Подписчик {key} на '{topic}': {err}")
            return {"key": key, "package": pkg, "ok": False, "exit_code": -1, "error": err, "output": ""}
        except Exception as exc:
            err = str(exc)
            self.context.log(f"❗ Сбой запуска подписчика {key} на '{topic}': {err}")
            return {"key": key, "package": pkg, "ok": False, "exit_code": -1, "error": err, "output": ""}

    def emit_topics(
        self,
        topics: List[str],
        payload: Optional[Dict[str, Any]] = None,
        source: str = "",
        strict: bool = False,
        dry_run: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Публикует событие (один или несколько связанных топиков с дедупликацией подписчиков)."""
        clean_topics = [str(t).strip() for t in topics if str(t or "").strip()]
        if not clean_topics:
            raise DeployEngineError("Не указано имя события (topic) для публикации.")
        primary_topic = clean_topics[0]
        is_dry = self.context.dry_run if dry_run is None else bool(dry_run)

        cur_depth = self._current_depth()
        if cur_depth >= self.MAX_EVENT_DEPTH:
            self.context.log(
                f"❗ Пропуск события '{primary_topic}': достигнута максимальная глубина вложенности ({self.MAX_EVENT_DEPTH})."
            )
            return {
                "ok": True,
                "topic": primary_topic,
                "source": source,
                "matched": 0,
                "executed": [],
                "failed": [],
                "skipped_reason": "max_depth",
            }

        payload_obj = payload if isinstance(payload, dict) else {}
        payload_json = json.dumps(payload_obj, ensure_ascii=False)
        subs = self.store.match_subscriptions(clean_topics, include_disabled=False)

        executed: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []
        for sub in subs:
            matched_topic = sub.get("_matched_topic") or primary_topic
            res = self._run_subscriber(sub, matched_topic, payload_json, source, cur_depth + 1, is_dry)
            if res.get("ok"):
                executed.append(res)
            else:
                failed.append(res)

        overall_ok = (len(failed) == 0) if strict else True
        return {
            "ok": overall_ok,
            "topic": primary_topic,
            "source": source,
            "matched": len(subs),
            "executed": executed,
            "failed": failed,
        }

    def emit(
        self,
        topic: str,
        payload: Optional[Dict[str, Any]] = None,
        source: str = "",
        strict: bool = False,
        dry_run: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Публикует одиночное событие в шину."""
        return self.emit_topics([topic], payload=payload, source=source, strict=strict, dry_run=dry_run)

    def emit_lifecycle(
        self,
        event_kind: str,
        pkg_name: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Безопасно публикует встроенное lifecycle-событие (<event_kind>:<pkg> и <event_kind>)."""
        if not pkg_name:
            return None
        full_payload = {"package": pkg_name, **(payload or {})}
        try:
            return self.emit_topics(
                [f"{event_kind}:{pkg_name}", event_kind],
                payload=full_payload,
                source="deploy-engine",
                strict=False,
            )
        except Exception as exc:
            self.context.log(f"❗ Предупреждение шины событий ({event_kind}:{pkg_name}): {exc}")
            return None

    def sync_from_installed(self, engine) -> Dict[str, Any]:
        """
        Пересинхронизирует все manifest-подписки из установленных пакетов (state.json + манифесты).
        Ручные подписки (origin='manual') и флаг manual_disabled сохраняются.
        """
        installed_map = engine.state_repo.get_state().get("installed", {})
        installed_names = set(installed_map.keys())

        data = self.store.load()
        stale_pkgs = {
            s.get("package")
            for s in data["subscriptions"]
            if s.get("origin", "manifest") == "manifest" and s.get("package") not in installed_names
        }
        stale_pkgs.update(p for p in list(data["emits"].keys()) if p not in installed_names)

        removed_stale = 0
        for stale in sorted(stale_pkgs):
            if stale:
                removed_stale += self.store.unregister_package_events(stale)

        synced_pkgs = 0
        total_subs = 0
        for pkg_name, entry in sorted(installed_map.items()):
            pkg_info = None
            lookup_key = entry.get("namespace") or pkg_name
            if engine.registry.has(lookup_key):
                pkg_info = engine.registry.get(lookup_key)
            elif engine.registry.has(pkg_name):
                pkg_info = engine.registry.get(pkg_name)
            elif entry.get("manifest_path") and os.path.isfile(entry["manifest_path"]):
                if engine.registry.register_external_manifest(entry["manifest_path"], pkg_name):
                    pkg_info = engine.registry.get(pkg_name)

            if pkg_info:
                total_subs += self.store.register_package_events(pkg_name, pkg_info.get("events"))
                synced_pkgs += 1

        return {
            "ok": True,
            "synced_packages": synced_pkgs,
            "manifest_subscriptions": total_subs,
            "removed_stale": removed_stale,
            "store_path": self.store.get_store_path(),
        }
