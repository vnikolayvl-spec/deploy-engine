"""
CLI-обработчик подкоманды `deploy-engine event` (emit, list, subscribe, unsubscribe, enable, disable, sync).
"""
import argparse
import json
from typing import Any, Dict, List

from lib.core.deploy_engine_error import DeployEngineError
from lib.utils import check_root


class EventCliHandler:
    """Обработка CLI-команд управления единой шиной событий Deploy Engine."""

    WRITE_SUBCOMMANDS = {"subscribe", "unsubscribe", "enable", "disable", "sync"}

    @staticmethod
    def _parse_payload(raw_data: Any) -> Dict[str, Any]:
        if not raw_data:
            return {}
        try:
            parsed = json.loads(str(raw_data))
        except json.JSONDecodeError as err:
            raise DeployEngineError(f"Некорректный JSON в --data: {err}")
        if not isinstance(parsed, dict):
            raise DeployEngineError("Параметр --data должен быть JSON-объектом (например: '{\"domain\":\"example.com\"}').")
        return parsed

    @staticmethod
    def _format_list(data: Dict[str, Any], topic_filter: str = "") -> str:
        subs = data.get("subscriptions") or []
        emits = data.get("emits") or {}
        lines: List[str] = []
        if topic_filter:
            lines.append(f"📣 Подписчики для события '{topic_filter}' ({len(subs)}):")
        else:
            lines.append(f"📣 Зарегистрированные подписки шины событий ({len(subs)}):")
        if not subs:
            lines.append("  (нет подписок)")
        else:
            for s in subs:
                state = "✅" if s.get("enabled", True) else "⏸"
                origin = s.get("origin", "manifest")
                ev_str = ", ".join(s.get("events") or [])
                lines.append(
                    f"  {state} {s['key']} [prio={s.get('priority', 50)}, {origin}] -> ({ev_str}) :: {s.get('command', '')}"
                )
        if not topic_filter and emits:
            lines.append("\n📡 Заявленные эмиттеры (emits):")
            for pkg_name, topics in sorted(emits.items()):
                lines.append(f"  • {pkg_name}: {', '.join(topics)}")
        return "\n".join(lines)

    @classmethod
    def handle_event(cls, engine, targets: List[str], args: argparse.Namespace) -> None:
        """Диспетчеризирует подкоманды `deploy-engine event <subcmd> ...`."""
        if not targets:
            raise DeployEngineError(
                "Укажите подкоманду event: emit | list | subscribe | unsubscribe | enable | disable | sync"
            )

        subcmd = str(targets[0]).strip().lower()
        rest = targets[1:]
        bus = engine.event_bus
        json_out = bool(getattr(args, "json_output", False))

        if subcmd in cls.WRITE_SUBCOMMANDS and not args.dry_run and engine.provider.requires_root():
            check_root()

        if subcmd == "emit":
            if not rest:
                raise DeployEngineError("Укажите имя события: deploy-engine event emit <topic> [--data JSON]")
            topic = rest[0]
            payload = cls._parse_payload(getattr(args, "event_data", None))
            source = str(getattr(args, "event_source", None) or "").strip()
            strict = bool(getattr(args, "event_strict", False))
            res = bus.emit(topic, payload=payload, source=source, strict=strict, dry_run=args.dry_run)
            if json_out:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                failed = res.get("failed") or []
                executed = res.get("executed") or []
                print(
                    f"📣 Событие '{topic}': найдено {res['matched']}, выполнено {len(executed)}, ошибок {len(failed)}."
                )
            if strict and not res.get("ok"):
                raise DeployEngineError(f"Событие '{topic}' завершилось с ошибками подписчиков ({len(res['failed'])}).")
            return

        if subcmd == "list":
            topic_filter = rest[0].strip() if rest else ""
            raw = bus.store.load()
            if topic_filter:
                matched = bus.store.match_subscriptions([topic_filter], include_disabled=True)
                view = {"topic": topic_filter, "subscriptions": matched, "emits": raw.get("emits", {})}
            else:
                view = raw
            if json_out:
                print(json.dumps(view, indent=2, ensure_ascii=False))
            else:
                print(cls._format_list(view, topic_filter=topic_filter))
            return

        if subcmd == "subscribe":
            if not rest:
                raise DeployEngineError(
                    "Укажите событие: deploy-engine event subscribe <pattern> --cmd '<команда>' [--id <id>]"
                )
            pattern = rest[0]
            cmd = str(getattr(args, "event_cmd", None) or "").strip()
            if not cmd:
                raise DeployEngineError("Укажите команду обработчика через флаг --cmd '<команда>'.")
            raw_prio = getattr(args, "repo_priority", None)
            sub = bus.store.add_manual_subscription(
                events=pattern,
                command=cmd,
                sub_id=getattr(args, "event_id", None),
                package=str(getattr(args, "event_pkg", None) or "manual"),
                priority=50 if raw_prio is None else int(raw_prio),
                timeout=int(getattr(args, "event_timeout", 120) or 120),
                desc=str(getattr(args, "comment", "") or ""),
            )
            if json_out:
                print(json.dumps(sub, indent=2, ensure_ascii=False))
            else:
                print(f"✅ Подписка зарегистрирована: {sub['key']} -> {', '.join(sub['events'])}")
            return

        if subcmd == "unsubscribe":
            if not rest:
                raise DeployEngineError("Укажите ключ подписки: deploy-engine event unsubscribe <pkg:id | id>")
            removed = bus.store.remove_subscription(rest[0])
            if json_out:
                print(json.dumps({"ok": True, "removed": removed}, indent=2, ensure_ascii=False))
            else:
                print(f"🧹 Подписка удалена: {removed['key']}")
            return

        if subcmd in ("enable", "disable"):
            if not rest:
                raise DeployEngineError(f"Укажите ключ подписки: deploy-engine event {subcmd} <pkg:id | id>")
            updated = bus.store.set_enabled(rest[0], enabled=(subcmd == "enable"))
            if json_out:
                print(json.dumps({"ok": True, "subscription": updated}, indent=2, ensure_ascii=False))
            else:
                label = "включена" if subcmd == "enable" else "отключена"
                print(f"✅ Подписка {updated['key']} {label}.")
            return

        if subcmd == "sync":
            engine.discover_packages(force_rescan=bool(getattr(args, "rescan", False)))
            res = bus.sync_from_installed(engine)
            if json_out:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                print(
                    f"🔄 Синхронизация шины завершена: пакетов {res['synced_packages']}, "
                    f"подписок из манифестов {res['manifest_subscriptions']}, удалено устаревших {res['removed_stale']}."
                )
            return

        raise DeployEngineError(
            f"Неизвестная подкоманда event '{subcmd}'. Доступны: emit, list, subscribe, unsubscribe, enable, disable, sync."
        )
