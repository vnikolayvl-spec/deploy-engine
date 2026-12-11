"""
Обработчик CLI-команд управления репозиториями (`deploy-engine repo add|list|remove|build` и `deploy-engine update`).
"""
import argparse
import json
from typing import List

from lib.core.deploy_engine_error import DeployEngineError
from lib.repo.repo_index_builder import RepoIndexBuilder


class RepoCliHandler:
    """Выполняет CLI-подкоманды `repo` и `update` с поддержкой --json."""

    @staticmethod
    def handle_update(engine, args: argparse.Namespace) -> None:
        results = engine.repo_manager.update_all(log_fn=None if args.json_output else engine.context.log)
        if args.json_output:
            print(json.dumps({"repos": results}, indent=2, ensure_ascii=False))
        elif not results:
            print("💡 Нет подключённых репозиториев. Добавьте источник командой: deploy-engine repo add <name> <url|github:owner/repo>")

    @staticmethod
    def handle_repo(engine, targets: List[str], args: argparse.Namespace) -> None:
        if not targets:
            raise DeployEngineError(
                "Укажите подкоманду repo: add <name> <url|github:owner/repo> | list | remove <name> | build <dir>."
            )
        sub = targets[0].lower()
        rest = targets[1:]

        if sub == "list":
            repos = engine.repo_manager.store.load_repos()
            if args.json_output:
                print(json.dumps({"repos": repos}, indent=2, ensure_ascii=False))
                return
            if not repos:
                print("💡 Подключённые репозитории отсутствуют.")
                return
            print("📦 Подключённые репозитории:")
            for r in repos:
                st = "✅" if r.get("enabled", True) else "⛔"
                extra = f" [tag={r['tag']}]" if r.get("type") == "github" else ""
                tok = f" [token_env={r['token_env']}]" if r.get("token_env") else ""
                print(f"  {st} {r['name']} ({r.get('type')}, priority={r.get('priority', 100)}): {r.get('url')}{extra}{tok}")
            return

        if sub == "add":
            if len(rest) < 2:
                raise DeployEngineError(
                    "Использование: deploy-engine repo add <name> <url|github:owner/repo> [--tag <tag>] [--priority <N>] [--token-env <VAR>]"
                )
            entry = engine.repo_manager.store.add_repo(
                name=rest[0],
                url_or_spec=rest[1],
                priority=int(getattr(args, "repo_priority", 100) or 100),
                tag=str(getattr(args, "repo_tag", "repo") or "repo"),
                token_env=getattr(args, "token_env", None),
            )
            if args.json_output:
                print(json.dumps(entry, indent=2, ensure_ascii=False))
            else:
                print(f"✅ Репозиторий '{entry['name']}' добавлен ({entry['type']}, priority={entry['priority']}).")
            return

        if sub == "remove":
            if not rest:
                raise DeployEngineError("Использование: deploy-engine repo remove <name>")
            removed = engine.repo_manager.store.remove_repo(rest[0])
            if args.json_output:
                print(json.dumps({"name": rest[0], "removed": removed}, indent=2, ensure_ascii=False))
            elif removed:
                print(f"✅ Репозиторий '{rest[0]}' удалён.")
            else:
                print(f"❗ Репозиторий '{rest[0]}' не найден.")
            return

        if sub == "build":
            if not rest:
                raise DeployEngineError("Использование: deploy-engine repo build <dir> [--base-url <url>] [--tag <tag>]")
            res = RepoIndexBuilder.build_index(
                packages_dir=rest[0],
                base_url=getattr(args, "base_url", None),
                github_tag=getattr(args, "repo_tag", None) if getattr(args, "repo_tag", None) != "repo" else None,
            )
            if args.json_output:
                print(
                    json.dumps(
                        {
                            "output_path": res["output_path"],
                            "package_count": res["package_count"],
                            "category_count": res.get("category_count", 0),
                        },
                        indent=2,
                        ensure_ascii=False,
                    )
                )
            else:
                print(
                    f"✅ Индекс репозитория создан: {res['output_path']} "
                    f"(пакетов: {res['package_count']}, категорий: {res.get('category_count', 0)})."
                )
            return

        raise DeployEngineError(f"Неизвестная подкоманда repo: '{sub}' (ожидается add, list, remove или build).")
