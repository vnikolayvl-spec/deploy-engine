"""
Хранилище подписок и эмиттеров единой шины событий Deploy Engine
({{DATA_DIR}}/events/subscriptions.json) с транзакционным откатом и разделением manifest/manual.
"""
import fnmatch
import json
import os
import re
import shutil
from typing import Any, Dict, List, Optional

from lib.config import DATA_PREFIX, ENGINE_DATA_DIR
from lib.core.deploy_engine_error import DeployEngineError
from lib.installer.transaction_manager import TransactionManager
from lib.lifecycle.hook_executor import HookExecutor


class EventSubscriptionStore:
    """Атомарное хранилище подписок Event Bus с поддержкой wildcard и LIFO-отката."""

    SCHEMA_VERSION = 1

    def __init__(self, provider=None, store_path: Optional[str] = None):
        self.provider = provider
        self._explicit_path = store_path

    def get_store_path(self) -> str:
        """Возвращает путь к файлу реестра подписок subscriptions.json."""
        if self._explicit_path:
            return os.path.abspath(self._explicit_path)
        if self.provider and getattr(self.provider, "is_sandbox", False):
            state_dir = self.provider.get_paths()["state_dir"]
            return os.path.join(state_dir, f"{DATA_PREFIX}deploy-engine", "events", "subscriptions.json")
        return os.path.join(ENGINE_DATA_DIR, "events", "subscriptions.json")

    @staticmethod
    def _empty_data() -> Dict[str, Any]:
        return {"version": EventSubscriptionStore.SCHEMA_VERSION, "emits": {}, "subscriptions": []}

    def load(self) -> Dict[str, Any]:
        """Считывает реестр подписок с диска (при отсутствии возвращает пустую структуру)."""
        path = self.get_store_path()
        if not os.path.isfile(path):
            return self._empty_data()
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict):
                return self._empty_data()
            emits = raw.get("emits") if isinstance(raw.get("emits"), dict) else {}
            subs = raw.get("subscriptions") if isinstance(raw.get("subscriptions"), list) else []
            return {"version": self.SCHEMA_VERSION, "emits": emits, "subscriptions": subs}
        except Exception:
            return self._empty_data()

    def save(self, data: Dict[str, Any], txn: Optional[TransactionManager] = None) -> str:
        """Атомарно сохраняет subscriptions.json с опциональной записью бэкапа в TransactionManager."""
        path = self.get_store_path()
        parent = os.path.dirname(path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent, mode=0o755, exist_ok=True)
            if txn is not None:
                txn.record_created_dir(parent)

        if txn is not None:
            if os.path.isfile(path):
                bkp = f"{path}.de_bak"
                shutil.copy2(path, bkp)
                txn.record_backup(path, bkp)
            else:
                txn.record_created_file(path)

        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
        os.chmod(path, 0o644)
        return path

    @staticmethod
    def _slugify(value: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(value or "").strip()).strip("-._").lower()
        return slug or "hook"

    @staticmethod
    def _normalize_patterns(raw_events: Any) -> List[str]:
        if isinstance(raw_events, str):
            parts = [p.strip() for p in raw_events.split(",") if p.strip()]
        elif isinstance(raw_events, list):
            parts = [str(p).strip() for p in raw_events if str(p or "").strip()]
        else:
            parts = []
        return list(dict.fromkeys(parts))

    @classmethod
    def normalize_subscription(
        cls,
        pkg_name: str,
        raw_sub: Dict[str, Any],
        origin: str = "manifest",
        used_ids: Optional[set] = None,
    ) -> Dict[str, Any]:
        """Валидирует и нормализует запись подписки."""
        patterns = cls._normalize_patterns(raw_sub.get("events") if raw_sub.get("events") is not None else raw_sub.get("event"))
        if not patterns:
            raise DeployEngineError(f"В подписке пакета '{pkg_name}' не указано событие (event/events).")
        command = str(raw_sub.get("command") or raw_sub.get("cmd") or "").strip()
        if not command:
            raise DeployEngineError(f"В подписке пакета '{pkg_name}' на {patterns} не указана команда (command).")
        if not HookExecutor.is_safe_shell_command(command, disallow_all_rm=True):
            raise DeployEngineError(
                f"Запрещено использование команды 'rm' в подписке на событие пакета '{pkg_name}': {command}"
            )

        base_id = cls._slugify(str(raw_sub.get("id") or patterns[0]))
        sub_id = base_id
        if used_ids is not None:
            idx = 2
            while sub_id in used_ids:
                sub_id = f"{base_id}-{idx}"
                idx += 1
            used_ids.add(sub_id)

        try:
            priority = int(raw_sub.get("priority", 50))
        except (TypeError, ValueError):
            priority = 50
        try:
            timeout = max(5, int(raw_sub.get("timeout", 120)))
        except (TypeError, ValueError):
            timeout = 120

        enabled = bool(raw_sub.get("enabled", True))
        return {
            "key": f"{pkg_name}:{sub_id}",
            "id": sub_id,
            "package": pkg_name,
            "events": patterns,
            "command": command,
            "priority": priority,
            "timeout": timeout,
            "enabled": enabled,
            "origin": origin,
            "desc": str(raw_sub.get("desc") or raw_sub.get("description") or "").strip(),
        }

    def register_package_events(
        self,
        pkg_name: str,
        events_spec: Optional[Dict[str, Any]],
        txn: Optional[TransactionManager] = None,
    ) -> int:
        """
        Регистрирует emits и manifest-подписки пакета.
        Сохраняет пользовательские отключения (manual_disabled) и не трогает ручные (origin='manual') подписки.
        """
        spec = events_spec if isinstance(events_spec, dict) else {}
        emits = self._normalize_patterns(spec.get("emits", []))
        raw_subs = spec.get("subscriptions") if isinstance(spec.get("subscriptions"), list) else []

        data = self.load()
        prev_disabled = {
            s.get("key"): bool(s.get("manual_disabled", False))
            for s in data["subscriptions"]
            if s.get("package") == pkg_name and s.get("origin") == "manifest"
        }

        kept = [
            s for s in data["subscriptions"]
            if not (s.get("package") == pkg_name and s.get("origin", "manifest") == "manifest")
        ]
        used_ids = {s.get("id") for s in kept if s.get("package") == pkg_name}

        new_subs: List[Dict[str, Any]] = []
        for raw_sub in raw_subs:
            if not isinstance(raw_sub, dict):
                continue
            norm = self.normalize_subscription(pkg_name, raw_sub, origin="manifest", used_ids=used_ids)
            if prev_disabled.get(norm["key"]):
                norm["enabled"] = False
                norm["manual_disabled"] = True
            new_subs.append(norm)

        if emits:
            data["emits"][pkg_name] = emits
        else:
            data["emits"].pop(pkg_name, None)

        data["subscriptions"] = kept + new_subs
        if emits or new_subs or os.path.isfile(self.get_store_path()):
            self.save(data, txn=txn)
        return len(new_subs)

    def unregister_package_events(self, pkg_name: str, txn: Optional[TransactionManager] = None) -> int:
        """Удаляет emits и все manifest-подписки пакета (ручные подписки не затрагивает)."""
        if not os.path.isfile(self.get_store_path()):
            return 0
        data = self.load()
        before = len(data["subscriptions"])
        had_emits = pkg_name in data["emits"]
        data["emits"].pop(pkg_name, None)
        data["subscriptions"] = [
            s for s in data["subscriptions"]
            if not (s.get("package") == pkg_name and s.get("origin", "manifest") == "manifest")
        ]
        removed = before - len(data["subscriptions"])
        if removed > 0 or had_emits:
            self.save(data, txn=txn)
        return removed

    def add_manual_subscription(
        self, events: Any, command: str, sub_id: Optional[str] = None, package: str = "manual", priority: int = 50, timeout: int = 120, desc: str = ""
    ) -> Dict[str, Any]:
        """Добавляет или обновляет ручную (origin='manual') подписку через CLI."""
        clean_pkg = self._slugify(package or "manual")
        data = self.load()
        raw_sub = {"id": sub_id, "events": events, "command": command, "priority": priority, "timeout": timeout, "enabled": True, "desc": desc}
        used_ids = None if sub_id else {s.get("id") for s in data["subscriptions"] if s.get("package") == clean_pkg}
        norm = self.normalize_subscription(clean_pkg, raw_sub, origin="manual", used_ids=used_ids)
        data["subscriptions"] = [s for s in data["subscriptions"] if s.get("key") != norm["key"]] + [norm]
        self.save(data)
        return norm

    def _find_single_index(self, subs: List[Dict[str, Any]], key_or_id: str) -> int:
        target = str(key_or_id or "").strip()
        if not target:
            raise DeployEngineError("Не указан идентификатор подписки (key или id).")
        for idx, sub in enumerate(subs):
            if sub.get("key") == target:
                return idx
        matches = [idx for idx, sub in enumerate(subs) if sub.get("id") == target]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            keys = ", ".join(subs[i]["key"] for i in matches)
            raise DeployEngineError(f"Найдено несколько подписок с id '{target}': {keys}. Укажите полный ключ <pkg>:<id>.")
        raise DeployEngineError(f"Подписка '{target}' не найдена в реестре событий.")

    def remove_subscription(self, key_or_id: str) -> Dict[str, Any]:
        """Удаляет подписку по ключу <pkg>:<id> или уникальному id."""
        data = self.load()
        removed = data["subscriptions"].pop(self._find_single_index(data["subscriptions"], key_or_id))
        self.save(data)
        return removed

    def set_enabled(self, key_or_id: str, enabled: bool) -> Dict[str, Any]:
        """Включает или временно отключает подписку (сохраняя состояние между sync)."""
        data = self.load()
        sub = data["subscriptions"][self._find_single_index(data["subscriptions"], key_or_id)]
        sub["enabled"] = bool(enabled)
        if sub.get("origin") == "manifest":
            if enabled: sub.pop("manual_disabled", None)
            else: sub["manual_disabled"] = True
        self.save(data)
        return sub

    @staticmethod
    def matches_topic(patterns: List[str], topic: str) -> bool:
        """Возвращает True, если topic соответствует хотя бы одному паттерну (точное совпадение или wildcard *)."""
        clean_topic = str(topic or "").strip()
        return bool(clean_topic) and any(fnmatch.fnmatchcase(clean_topic, pat) for pat in patterns if pat)

    def match_subscriptions(self, topics: List[str], include_disabled: bool = False) -> List[Dict[str, Any]]:
        """Возвращает отсортированный по priority список уникальных подписок для одного или нескольких топиков."""
        data = self.load()
        matched: List[Dict[str, Any]] = []
        seen_keys: set = set()
        for sub in data["subscriptions"]:
            if (not include_disabled and not sub.get("enabled", True)) or sub.get("key") in seen_keys:
                continue
            patterns = sub.get("events") or []
            for topic in topics:
                if self.matches_topic(patterns, topic):
                    matched.append({**sub, "_matched_topic": topic})
                    seen_keys.add(sub.get("key"))
                    break
        matched.sort(key=lambda s: (int(s.get("priority", 50)), str(s.get("package", "")), str(s.get("key", ""))))
        return matched
