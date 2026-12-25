# 🤖 Deploy Engine (версия 4.6.0) — Техническая спецификация для LLM

Данный документ описывает архитектуру, модульную структуру, правила разработки, ключи CLI и переменные окружения `deploy-engine` для языковых моделей и разработчиков.

---

## 🔒 Архитектурные ограничения и правила кода

1. **Строго 1 класс на файл**: каждый `.py` файл содержит не более одного класса (либо чистые функции-утилиты, если класса нет).
2. **Максимум 300 строк на файл**: ни один `.py` файл не должен превышать 300 строк кода.
3. **Полноширинные иконки в TUI (`East_Asian_Width = W`)**: запрещено использовать составные эмодзи с `U+FE0F` и узкой шириной `N`. Используются только полноширинные символы (`❗`, `🔧`, `🔄`, `🧹`, `🔒`, `⏰`, `💡`, `✅`, `❌`, `📦`, `📋`, `🚀`, `⏳`).
4. **Универсальные русские хоткеи**: все горячие клавиши в TUI и модальных окнах поддерживают маппинг `ЙЦУКЕН <-> QWERTY` (`q-q` / `й-й`, `e` / `у`, `y`/`н`, `n`/`т`).
5. **Безопасность и идемпотентность**:
   - Запрещено вызывать `rm` напрямую в хуках манифеста (`pre_install`, `post_install`, `pre_uninstall`, `post_uninstall`) и в обработчиках подписок шины событий (`events.subscriptions`, `event subscribe`).
   - Скрипты, вызываемые из хуков, проверяются статическим аудитором (`HookScriptAuditor`, в TUI — `HookAuditModal`) и выполняются под runtime PATH-обёрткой `RmGuardRunner` (логирует все вызовы `rm` и блокирует удаление системных корней и путей глубиной `< 2` с LIFO-откатом; в неинтерактивном режиме выполнение разрешается под защитой обёртки).
   - Любая транзакция установки поддерживает атомарный LIFO-откат (`TransactionManager`) при ошибке или `Ctrl+C` (включая откат зарегистрированных подписок шины событий).
   - Юниты `data` (`/var/lib/de_<pkg>`) никогда не перезаписываются при переустановке (при явном `mode` в манифесте обновляются только права).
   - Юниты `env` (`/etc/default/de_<pkg>/<pkg>.env`) обновляются неразрушающим образом (`EnvUpsertManager`) с соблюдением явного `mode` и согласованных прав родительского каталога (`0700`/`0750`/`0755`), сброс — только по `--clean-env`.
   - Python-зависимости (`python_packages`) устанавливаются в управляемый `venv` (`{{OPT_DIR}}/de_deploy-engine/venv` по умолчанию или `{{OPT_DIR}}/de_<pkg>/venv` при `"venv": "isolated"`), без PEP 668.
   - Уже установленные зависимости (`requires`) автоматически пропускаются при `install` и `reinstall` (`DependencyGraph.resolve_install_order`).
   - Токены доступа к репозиториям никогда не хранятся в `repos.json` (только имя переменной окружения `token_env`; для GitHub поддерживается автоматический fallback на `git credential fill` со сбросом привилегий до `SUDO_USER`, отключаемый через `DE_DISABLE_GIT_CREDENTIAL=1`); загружаемые `.depkg` обязательно проверяются по `sha256` до безопасной staging-распаковки.

---

## 📁 Структура директорий и модулей

```text
deploy-engine/
├── manifest.json              # Манифест для самоустановки движка в /opt/de_deploy-engine
├── deploy.env                 # Шаблон системной конфигурации (/etc/default/de_deploy-engine/deploy-engine.env)
├── VERSION.txt                # Номер версии (4.6.0)
├── COMMIT.txt                 # Описание текущего релиза
├── CHANGELOG.txt              # История изменений по версиям
├── README.md                  # Пользовательская документация с описанием всех ключей и ENV
├── LLM.md                     # Архитектурная спецификация для ИИ (этот файл)
├── .github/workflows/
│   ├── ci-release.yml         # CI-проверки Python, unittest и публикация в pre-release test (на test) или v<ver> (на main)
│   └── promote-release.yml    # Автопромоушен проверенных архивов из test в стабильный релиз v<ver> при merge в main
├── scripts/
│   ├── deploy-engine.sh       # Системный CLI лаунчер -> {{SYS_BIN}}/deploy-engine
│   └── deploy-ui.sh           # Системный TUI лаунчер -> {{SYS_BIN}}/deploy-ui
├── web/                       # Нативный веб-модуль de-web (schema_version: 2, type: "web")
│   ├── web.json               # Метаданные модуля, ACL-права и роли
│   ├── api.py                 # JSON stdin/stdout API с серверной проверкой ACL (DeployEngineWebApi)
│   ├── engine_bridge.py       # Мост к Engine: состояние, предпросмотр плана, детали, логи, git sync (EngineBridge)
│   ├── env_service.py         # Инспекция .env (--show), форма и сохранение пресетов (EnvWebService)
│   ├── job_store.py           # Хранилище задач (0600), NDJSON-логи, live-lock, SIGINT-отмена (JobStore)
│   ├── job_worker.py          # Отвязанный фоновый воркер выполнения плана с LIFO-откатом (JobWorker)
│   └── ui.js                  # Собранный ESM-бандл интерфейса (node deploy-packages/_devkit/build-module.mjs deploy-engine)
├── web-src/                   # Исходники UI веб-модуля (Preact + TypeScript, токены --de-*, алиас @de/sdk)
│   ├── index.tsx              # Корневой компонент DeployEngineConsole и mount(container, sdk)
│   ├── types.ts               # Типы контракта API и состояния
│   ├── styles.ts              # Локальные стили модуля поверх CSS-токенов панели
│   └── components/            # PackageTreePanel, PackageDetailsModal, EnvWizardModal, JobMonitorModal, JobHistoryTab
├── tests/                     # Модульные и интеграционные тесты (unittest, включая test_repo_categories.py и test_web_module.py)
└── files/
    ├── main.py                # Единая точка входа (CLI + TUI, <= 300 строк)
    ├── app.env.example        # Пример локального файла конфигурации
    └── lib/
        ├── config.py          # Иерархический загрузчик конфигурации и путей
        ├── engine.py          # Реэкспорт фасада Engine
        ├── ui_app.py          # Главный 3-колоночный экран TUI (DeployApp, заголовок с версией и unit_actions)
        ├── utils.py           # Проверка прав root, авторазвертывание .venv для Textual и маппинг хоткеев
        ├── core/
        │   ├── engine.py                    # Главный фасад оркестратора (Engine)
        │   ├── package_uninstaller.py       # Удаление пакетов, очистка isolated venv, отписка от шины и pkg.uninstalled
        │   ├── package_staging_helper.py    # Staging-распаковка .depkg/repo-пакетов, снимок manifest.json и unit_hashes
        │   ├── cli_dispatcher.py            # Диспетчер CLI-команд (version, upgrade, config --show/--apply, repo, update, event)
        │   ├── version_utils.py             # SemVer-утилиты, проверка ограничений requires и min_engine_version
        │   ├── upgrade_manager.py           # Менеджер SemVer-обновлений (upgrade [pkg|all]) с автобэкапом
        │   ├── execution_context.py         # Контекст выполнения, потоковый запуск процессов, статусы пакетов и фазы активности
        │   ├── completion_provider.py       # Генератор подсказок автодополнения (commands|packages|installed) для Zsh/Bash
        │   ├── deploy_engine_error.py       # Базовое исключение DeployEngineError
        │   ├── manifest_validation_error.py # Ошибка валидации манифеста
        │   ├── name_collision_error.py      # Ошибка коллизии коротких имен пакетов
        │   ├── dependency_cycle_error.py    # Ошибка циклической зависимости
        │   └── rollback_error.py            # Ошибка отката транзакции
        ├── discovery/
        │   ├── archive_package_loader.py    # Индексация без распаковки и безопасная staging-распаковка .depkg / .tar.gz
        │   ├── directory_crawler.py         # Обходчик дерева папок и пакетных архивов (игнорирует _*)
        │   ├── category_manifest_parser.py  # Парсер category.json
        │   ├── manifest_parser.py           # Парсер и нормализатор manifest.json (включая on_env_change, unit_effects)
        │   ├── name_collision_resolver.py   # Разрешение имен, пространств имен и алиасов по имени папки
        │   ├── package_cache_manager.py     # Кэширование реестра в packages.json с TTL 60 минут
        │   ├── package_registry.py          # Центральный реестр пакетов, архивов, категорий и подсказок (suggest_similar)
        │   └── target_validator.py          # Валидация целей и мягкие предупреждения о ненайденных пакетах
        ├── repo/
        │   ├── git_credential_resolver.py   # Неинтерактивное получение GitHub-токена из `git credential fill` (с fallback на SUDO_USER)
        │   ├── platform_target.py           # Определение хост-платформы, разбор суффиксов abi3 и ранжирование совместимости
        │   ├── repo_config_store.py         # Управление repos.json и путями кэша (токены только через token_env)
        │   ├── github_release_client.py     # Клиент HTTP и GitHub Releases API (ETag/304, ENV -> git credential fill, 401/403/404 fallback)
        │   ├── repo_index_builder.py        # Рекурсивный генератор index.json с категориями (category.json, sha256, patches[])
        │   ├── repo_registry_bridge.py      # Мост кэша репозиториев в PackageRegistry (папки repo/<r>/<cat> и алиасы)
        │   ├── repo_manager.py              # Обновление кэша, SemVer/priority резолвер и SHA-256 верификация .depkg
        │   └── repo_cli.py                  # Обработчик CLI-команд repo add|list|remove|build и update
        ├── dependencies/
        │   ├── dependency_graph.py          # Топологическая сортировка зависимостей и фильтрация установленных (resolve_install_order)
        │   ├── system_pkg_manager.py        # Пакетная установка системных зависимостей через провайдер ОС
        │   ├── python_pkg_manager.py        # Управляемый shared/isolated venv и установка python_packages через <venv>/bin/python -m pip
        │   └── node_pkg_manager.py          # Установка npm зависимостей
        ├── events/
        │   ├── event_store.py               # Центральный реестр подписок {{DATA_DIR}}/events/subscriptions.json (origin manifest/manual)
        │   ├── event_bus.py                 # Шина событий (exact + wildcard, RmGuardRunner, DE_EVENT_DEPTH <= 3, изоляция ошибок)
        │   └── event_cli.py                 # Обработчик CLI-команды event emit|list|subscribe|unsubscribe|enable|disable|sync
        ├── providers/
        │   ├── base_provider.py             # Абстрактный провайдер окружения ОС
        │   ├── linux_provider.py            # Провайдер Linux (systemd + apt/dnf/yum/apk/pacman с кэш-TTL 60 мин и фазами TUI)
        │   ├── macos_provider.py            # Провайдер macOS (launchd .plist + brew/port + root/user пути)
        │   ├── sandbox_provider.py          # Провайдер локальной песочницы (--sandbox)
        │   ├── provider_factory.py          # Фабрика провайдеров окружения
        │   └── systemd_to_plist_converter.py# Конвертер .service + .timer + .env -> launchd XML .plist
        ├── installer/
        │   ├── unit_path_resolver.py        # Расчет системных путей и прав доступа (включая нативный тип web)
        │   ├── selective_unit_runner.py     # Точечное обновление юнитов (<pkg>:<unit>, --only, --unit-type, проверка web.json)
        │   ├── data_unit_installer.py       # Установка постоянных данных (/var/lib/de_<pkg>) без перезаписи
        │   ├── transaction_manager.py       # Журнал транзакций с атомарным LIFO-откатом
        │   └── file_installer.py            # Копирование файлов/директорий, симлинки, декларативные dirs/chmod и xattr macOS
        ├── env/
        │   ├── env_generator.py             # Генератор #GEN:...# и безопасное раскрытие #SKIP#
        │   ├── env_parser.py                # Парсер .env с сохранением комментариев, инлайн-комментариев, #AUTO#, #GEN#, #SKIP#
        │   ├── env_inspector.py             # Команда config <pkg> --show [--json] [--reveal]
        │   ├── env_reload_service.py        # Live-применение .env (--apply) и политика on_env_change (systemd / launchd .plist)
        │   ├── secret_masker.py             # Маскирование секретов в логах и таблицах
        │   ├── env_upsert_manager.py        # Неразрушающий upsert .env с переносом комментариев, пресетами и генерацией #GEN#
        │   ├── env_config_editor.py         # Команда deploy-engine config <pkg> [--preset] [--no-apply] (vim -> vi -> nano)
        │   └── env_confirmation_gate.py     # Барьер подтверждения .env с интерактивным #GEN# и поддержкой #SKIP#
        ├── lifecycle/
        │   ├── hook_context.py              # Интерполяция макросов ({{SYS_BIN}}, {{ENV_DIR}}, {{DATA_DIR}}, {{OPT_DIR}})
        │   ├── hook_script_auditor.py       # Статический аудитор скриптов хуков на rm / find -delete / shutil.rmtree
        │   ├── rm_guard_runner.py           # Runtime PATH-обёртка rm (логирование и блокировка системных путей / depth < 2)
        │   └── hook_executor.py             # Выполнение хуков с запретом прямого rm и защитой RmGuardRunner
        ├── state/
        │   ├── state_repository.py          # Управление state.json (manifest_path, unit_hashes, source, version_history)
        │   ├── unit_hash_calculator.py      # Детерминированный расчёт SHA-256 по юнитам (фундамент .depatch)
        │   ├── package_inspector.py         # Инспекция пакетов (list, info, SemVer-статусы, логи install_DATE.log)
        │   └── backup_manager.py            # Версионированные бэкапы и восстановление (backup / restore)
        ├── remote/
        │   ├── ssh_client.py                # Выполнение команд и передача файлов через ssh/scp (включая TTY -t)
        │   ├── remote_cmd_builder.py        # Построение удалённых команд CLI и проброс флагов repo/update/--only
        │   └── remote_deployer.py           # Двухуровневый удаленный деплой (Полный и Сокращенный режимы, Remote TUI)
        └── ui/
            ├── activity_indicator.py        # Неблокирующий Брайль-спиннер, счетчик [MM:SS] и метки времени [HH:MM:SS]
            ├── tree_state_keeper.py         # Сохранение и восстановление раскрытых веток, курсора и скролла дерева TUI
            ├── plan_executor.py             # Построение порядка вкладок и выполнение плана (включая __unit_updates__)
            ├── package_tree.py              # Дерево пакетов, бэкапов, web-юнитов, SemVer-бейджей и выбора юнитов
            ├── plan_preview.py              # Виджет предпросмотра плана развертывания
            ├── hook_audit_modal.py          # Модальное окно подтверждения скриптов хуков с rm (поддержка ЙЦУКЕН)
            ├── env_editor_modal.py          # Компактное модальное окно редактирования .env [E] (кнопка 🔄 #GEN# и on_env_change)
            ├── package_env_panel.py         # Встроенная панель подтверждения .env на вкладке пакета (кнопка 🔄 #GEN#)
            ├── execution_modal.py           # Многовкладочное окно выполнения с барьерами .env и HookAuditModal
            ├── package_details_modal.py     # Карточка пакета (инфо, лог установки, статус/логи службы)
            └── styles.py                    # Таблица стилей CSS для Textual
```

---

## 🔑 Ключи запуска (`main.py`) и переменные ENV

### Ключи командной строки
- **Позиционные аргументы (`pos_args`)**: команда (`install`, `uninstall`, `reinstall`, `upgrade`, `config`, `backup`, `restore`, `list`, `info`, `completion`, `scan`, `repo`, `update`, `event`, `tui`, `version`, `help`) и цели (`<pkg>`, `<repo>/<pkg>`, `<pkg>:<unit>` или путь к `.depkg`/`.tar.gz`).
- **`--version`, `-V`**: вывод текущей версии Deploy Engine (`v4.6.0`).
- **`--tui`, `-u`**: принудительный запуск TUI.
- **`--info`, `-i [ПАКЕТ]`**: вывод подробной карточки пакета в CLI.
- **`--preset`**: открыть/показать/применить пресет из внутреннего хранилища вместо системного `.env` (для команды `config`).
- **`--show`**: показать таблицу или JSON развернутых значений `.env` с учетом `#AUTO#` и источников (для `config`).
- **`--reveal`**: показать секреты без маскирования (вместе с `config --show`).
- **`--apply`**: применить `.env` к системе и выполнить политику `on_env_change` без переустановки пакета (для `config`).
- **`--no-apply`**: отключить запрос на применение изменений и перезапуск службы после закрытия редактора (`config`).
- **`--tag <ТЕГ>`**: тег GitHub Release (по умолчанию `repo`, для `repo add` / `repo build`).
- **`--priority <N>`**: приоритет (`repo add` — по умолчанию `100`; `event subscribe` — порядок выполнения, по умолчанию `50`).
- **`--token-env <VAR>`**: имя переменной окружения с токеном доступа (для приватных репозиториев; сырые токены отвергаются).
- **`--base-url <URL>`**: базовый URL для ссылок в `index.json` (для `repo build`).
- **`--data <JSON>`**: JSON-данные события (`event emit`, передаётся подписчикам в `DE_EVENT_DATA`).
- **`--source <ПАКЕТ>`**: имя пакета-источника события (`event emit`, `DE_EVENT_SOURCE`).
- **`--strict`**: вернуть ненулевой код при ошибке любого подписчика (`event emit`).
- **`--cmd <КОМАНДА>`**: команда обработчика события (`event subscribe`, без `rm`).
- **`--id <ID>`**: идентификатор подписки (`event subscribe`).
- **`--package <ПАКЕТ>`**: владелец подписки (`event subscribe`, по умолчанию `manual`).
- **`--timeout <СЕК>`**: таймаут обработчика события в секундах (по умолчанию `120`).
- **`--only <u1,u2>`**: точечное обновление выбранных юнитов через запятую.
- **`--unit-type <ТИП>`**: точечное обновление юнитов указанного типа (`web`, `file`, `script`, `unit`, `env`, `data`, `symlink`).
- **`--with-hooks`**: запускать `post_install` хуки также при точечном обновлении отдельных юнитов.
- **`--manifest`, `-m <ПУТЬ>`**: путь к `manifest.json`, архиву `.depkg`/`.tar.gz` или папке пакетов.
- **`--packages-dir`, `-d <ПУТЬ>`**: корневая директория дерева пакетов.
- **`--comment`, `-c <ТЕКСТ>`**: комментарий к бэкапу (`backup`).
- **`--backup`, `-b <СЕЛЕКТОР>`**: номер, штамп времени или имя архива для `restore`.
- **`--list`, `-l`**: вывод списка доступных бэкапов (`backup` / `restore`).
- **`--sandbox [ОС]`**: режим песочницы (`debian`, `ubuntu`, `alpine`, `arch`, `fedora`, `macos`).
- **`--sandbox-dir <ПУТЬ>`**: директория песочницы (по умолчанию `./.de_sandbox`).
- **`--dry-run`, `-n`**: холостой прогон без изменения диска.
- **`--purge`**: полное удаление каталогов `ENV` и `Data` при `uninstall`.
- **`--clean-env`**: перезапись существующего `.env` шаблоном при установке.
- **`--rescan`**: принудительное обновление `packages.json`.
- **`--remote`, `-r [user@]host[:port]`**: удаленное выполнение по SSH.
- **`--remote-dir <ПУТЬ>`**: каталог `deploy-engine` на удаленном сервере (по умолчанию `/opt/de_deploy-engine`).
- **`--config <ФАЙЛ>`**: путь к кастомному `.env` файлу движка.
- **`--yes`, `-y`**: неинтерактивный режим CLI (автогенерация `#GEN#`, дефолты `.env`, хуки с `rm` выполняются под защитой `RmGuardRunner`).
- **`--json`**: вывод в формате JSON.
- **`--verbose`, `-v`**: подробный отладочный вывод.

### Переменные окружения (`ENV`)
- `DE_CONFIG_PATH` — путь к кастомному `.env` конфигурации движка.
- `DE_NONINTERACTIVE` — неинтерактивный режим (`1` / `true`).
- `DE_DATA_DIR` — каталог данных движка (`/var/lib/de_deploy-engine`).
- `DE_PACKAGES_DIR` — каталог пакетов (`/var/lib/de_deploy-engine/packages` или `./packages`).
- `DE_PACKAGES_CACHE` — файл кэша манифестов (`packages.json`).
- `DE_LOCAL_ENV_DIR` — каталог локальных пресетов (`./env` или `/var/lib/de_deploy-engine/env`).
- `DE_BACKUP_DIR` — каталог бэкапов (`./backup` или `/var/lib/de_deploy-engine/backup`).
- `DE_REMOTE_ENGINE_DIR` — путь к движку на удаленном хосте (`/opt/de_deploy-engine`).
- `DE_SYS_BIN` — путь к системным бинарникам (`#AUTO#`: `/usr/local/bin` / `/opt/homebrew/bin` / `~/.local/bin`).
- `DE_SYS_SYSTEMD` — путь к юнитам служб (`#AUTO#`: `/etc/systemd/system` / `/Library/LaunchDaemons` / `~/Library/LaunchAgents`).
- `DE_ENV_PATH` — путь к каталогу окружения (`#AUTO#`: `/etc/default` / `~/.config/deploy-engine/default`).
- `DE_STATE_DIR` — путь к каталогу состояния (`#AUTO#`: `/var/lib` / `~/.local/state/deploy-engine`).
- `DE_OPT_DIR` — путь к каталогу рабочих файлов пакетов (`#AUTO#`: `/opt` / `~/.local/opt`).
- `DE_VENV_PATH` — путь к общему виртуальному окружению Python (`#AUTO#`: `{{OPT_DIR}}/de_deploy-engine/venv`).
- `DE_REPOS_FILE` — путь к файлу конфигурации репозиториев (`repos.json`).
- `DE_REPOS_CACHE_DIR` — каталог кэша индексов и `.depkg` репозиториев (`/var/cache/de_deploy-engine/repos`).
- `DE_GITHUB_API_BASE` — базовый URL GitHub Releases API (`https://api.github.com`).
- `DE_GITHUB_WEB_BASE` — базовый URL прямых загрузок GitHub Releases (`https://github.com`).
- `DE_DISABLE_GIT_CREDENTIAL` — отключение автополучения GitHub-токена через `git credential fill` (`1` / `true`).
- `DE_EVENT_DEPTH` — служебный счётчик глубины каскадного вызова шины событий (лимит `3`).
