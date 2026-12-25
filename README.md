# 🔧 Deploy Engine (версия 4.6.0)

**Deploy Engine** — модульный, кроссплатформенный и автономный оркестратор развертывания инфраструктуры и пакетный менеджер в концепции **Infrastructure-as-Code (IaC)** на Python.

Движок позволяет декларативно управлять системными службами (`systemd` в Linux и `launchd` `.plist` в macOS), веб-модулями (`type: "web"`), исполняемыми скриптами, конфигурационными файлами, директориями, правами доступа, постоянными динамическими данными (базами данных), резервными копиями, пакетными архивами (`.depkg` / `.tar.gz`), удалёнными репозиториями (HTTP и GitHub Releases), управляемыми Python `venv`, единой шиной событий между пакетами (`event`) и защищенными переменными окружения с помощью JSON-манифестов (`manifest.json` и `category.json`).

---

## ✨ Ключевые возможности

- **Единая точка входа (`files/main.py`)**:
  - Запуск без CLI-команды (или с флагом `--tui` / `-u`) открывает интерактивный графический TUI-интерфейс (с отображением версии в заголовке и сохранением раскрытых веток дерева при пересборке).
  - Запуск с командой (`install`, `uninstall`, `reinstall`, `upgrade`, `config`, `backup`, `restore`, `list`, `info`, `completion`, `scan`, `repo`, `update`, `event`, `version`, `help`) или флагами `--version` (`-V`), `--info` (`-i`) работает в CLI-режиме.
  - Детерминированный порядок установки: жесткие `requires` (с валидацией SemVer-ограничений `>=`, `<=`, `~=`, `==`, `!=`), затем мягкие `"after"` среди пакетов плана, затем исходный порядок аргументов CLI.
  - **Строгое соблюдение `mode`/`chmod`**: явно указанный `mode` в `manifest.json` применяется единообразно для всех типов юнитов (`env`, `file`, `web`, `script`, `data`), согласованно выставляет права на родительский каталог (`0700`/`0750`/`0755`), сохраняется при `config --apply` / в TUI и обновляет права существующих `data`-путей без перезаписи данных.
  - **Управляемый Python `venv`**: единый общий venv в `{{OPT_DIR}}/de_deploy-engine/venv` (вне `files/`, не затирается при обновлении движка) с опциональным изолированным окружением пакета `"venv": "isolated"` (`{{OPT_DIR}}/de_<pkg>/venv`, удаляется при `uninstall`), автоматическим созданием через `python3 -m venv`, установкой `python_packages` через `<venv>/bin/python -m pip` (без PEP 668) и макросами `{{VENV_PATH}}`, `{{PKG_VENV}}`, `{{PKG_PYTHON}}`.
  - **Единая шина событий (`deploy-engine event ...`)**: центральный реестр подписок `{{DATA_DIR}}/events/subscriptions.json` (переживает обновления движка), декларативные подписки `events.subscriptions` в `manifest.json` с транзакционной регистрацией и LIFO-откатом, встроенные события жизненного цикла (`pkg.installed`, `pkg.upgraded`, `pkg.uninstalled`, `pkg.env_changed` и адресные `:<pkg>`), поддержка точного совпадения и wildcard (`vpn.*`, `pkg.*`), динамический CLI (`emit|list|subscribe|unsubscribe|enable|disable|sync`), защита от `rm` и рекурсии (`DE_EVENT_DEPTH <= 3`).
  - Поддержка версионирования SemVer для пакетов и движка (`min_engine_version`, `version_history` и `unit_hashes` в `state.json`, команда `upgrade [pkg|all]` с автобэкапом).
  - Точечное обновление отдельных юнитов (`deploy-engine reinstall <pkg>:<unit>`, `--only`, `--unit-type`, пропуск `post_install` по умолчанию до передачи `--with-hooks`) и нативный тип юнита `"type": "web"` (`{{OPT_DIR}}/de_<pkg>/web`).
  - **Двухконтурная защита `rm` в скриптах хуков**: статический аудит скриптов из `pre/post_install` и `pre/post_uninstall` с подтверждением в интерактивном CLI/TUI (`HookScriptAuditor`, `HookAuditModal`) и runtime PATH-обёртка `RmGuardRunner` (логирует все реальные вызовы `rm` и безусловно блокирует удаление системных путей и путей глубиной `< 2` с LIFO-откатом; в неинтерактивном режиме выполнение идёт под защитой обёртки).
  - **Умная работа с `.env`, `#GEN#` и live-применение**: интерактивный выбор генерации или ручного ввода для `#GEN#`/`#GEN:...#` в CLI и кнопка `🔄` в TUI (тихая автогенерация в `--yes`/non-TTY), команда `deploy-engine config <pkg> --apply`, предложение применения после закрытия редактора (`--no-apply` для отключения) и политика `on_env_change` (`restart`/`reload`/`apply`/`command`/`none`, пересборка `.plist` на macOS `launchd`), а также `#AUTO#`, `#SKIP#` и `config --show`.
  - **Архивы `.depkg`/`.tar.gz`, иерархия категорий и мульти-источниковые репозитории**: индексация архивов без распаковки, безопасная staging-распаковка (защита от path-traversal и symlink-escape), сохранение снимка `manifest.json` в `/var/lib/de_<pkg>/manifest.json`, рекурсивная генерация `index.json` с поддержкой вложенных категорий (`category.json`, `categories`, иерархический `url` и плоский `asset_name`), восстановление дерева папок `repo/<имя>/<категория>` и алиасов `<категория>/<пакет>`, подключение нескольких источников (`local`, `http`, `github:owner/repo`) в `repos.json` с приоритетами, `ETag`-кэшем, автоавторизацией для приватных GitHub-репозиториев через `ENV[token_env]` -> `git credential fill` (с поддержкой `sudo` и `osxkeychain` / `~/.git-credentials`), обязательной проверкой `sha256` и фундаментом под инкрементальные патчи `.depatch` (`unit_hashes` и `patches[]`).
  - Централизованное снятие атрибута `com.apple.quarantine` на macOS и корректный перехват `Ctrl+C` (`KeyboardInterrupt`) с атомарным `LIFO`-откатом (`TransactionManager`).
- **Алиасы по имени папки, автопоиск каталогов и фильтрация шаблонов**:
  - Автоматический поиск репозитория пакетов по трем стандартным названиям: `packages`, `deploy-packages`, `deploy_packages`.
  - Автоматическая регистрация алиасов как по каноническому имени пакета, так и по имени его папки на диске (например, `vpn-server/amneziawg` и `amneziawg` -> `vpn-server/awg`).
  - Автоматическое игнорирование шаблонных и служебных директорий с префиксом `_` (`_template-py`, `_template-ts`).
- **Интеллектуальный кэш метаданных (`packages.json`)**:
  - При запуске структура пакетов мгновенно считывается из кэша, если возраст кэша не превышает **60 минут** и файлы манифестов не изменялись.
  - Команда `scan` или флаг `--rescan` принудительно переобходят файловую систему и обновляют кэш.
- **Сохранение пути к манифесту в `state.json` и приоритет манифестов**:
  - При установке каждого пакета в `/etc/default/state.json` сохраняется абсолютный путь к его `manifest.json` (`manifest_path`).
  - Установленные пакеты вне текущего манифеста догружаются с пометкой `(внешний)` (полная функциональность) или `! (манифест удален)` (управление службой и просмотр логов).
- **Потоковое логирование операций (`install_DATE.log`)**:
  - Построчный потоковый вывод (`stdout` + `stderr`) пакетных менеджеров (`apt-get`, `dnf`, `apk`, `pacman`, `brew`), `pip`, `npm` и хуков в реальном времени в окно TUI и в `/var/lib/de_<pkg>/install_YYYYMMDD_HHMMSS.log`.
- **Хранилище постоянных динамических данных (`data`) и неразрушающий `.env` (`EnvUpsertManager`)**:
  - Юниты `data` (`/var/lib/de_<pkg>/`) никогда не перезаписываются при обновлении или переустановке.
  - Юниты `env` (`/etc/default/de_<pkg>/<pkg>.env`) дополняются только новыми ключами без затирания существующих секретов (сброс только по `--clean-env`).

---

## 💻 Графический TUI-интерфейс (Textual)

Трехколоночный интерфейс на всю высоту терминала (все иконки подобраны со строгой шириной `East_Asian_Width=W` для идеального выравнивания рамок в macOS Terminal и iTerm2):

1. **Левая колонка — единый список пакетов (`📦 Пакеты`)**:
   - Отображает пакеты с запланированными действиями, их **транзитивные зависимости** (с пометкой `(зависимость)`) и уже установленные в системе пакеты.
   - Пакеты с действиями и их зависимости всегда выводятся вверху списка (`+` установка, `↻` переустановка, `-` удаление, `💾` бэкап, `🔄` восстановление).
   - **Клик или нажатие `Enter`** на пакете открывает модальное окно **карточки пакета (`PackageDetailsModal`)** с вкладками `📋 Информация`, `📜 Лог установки`, `🔧 Логи службы` и кнопками управления службой/пакетом.
2. **Центральная колонка — дерево пакетов и предпросмотр плана**:
   - Установленные пакеты содержат вложенный пункт **«💾 Создать бэкап»** и список **«🔄 Восстановить из бэкапа»**.
3. **Правая колонка — настройки Sandbox и выполнение в TUI (`ExecutionModal`)**:
   - Переключение режима песочницы (`Sandbox`) и целевой ОС (`debian`, `ubuntu`, `alpine`, `arch`, `fedora`, `macos`) на лету.
   - Нажатие **«Выполнить план»** открывает многовкладочное модальное окно **`ExecutionModal`**:
     - Вкладка **`📋 Общий лог`** и отдельные вкладки **`📦 <пакет>`** для каждого устанавливаемого пакета (уже установленные в системе зависимости автоматически пропускаются как при `install`, так и при `reinstall`).
     - На вкладках раздельно отображаются **статус принятия `.env`** (`❗` — не заполнены обязательные поля, `🔧` — ожидает подтверждения, `🔒` — `.env` принят) и **статус установки пакета** (`📦` в очереди -> `⏳` выполняется -> `✅` сразу по завершении установки пакета, либо `❌` при ошибке).
     - На вкладке каждого пакета с `.env` размещена встроенная компактная панель **`PackageEnvPanel`** (перекрывающая пустой лог до подтверждения).
     - **Обязательное подтверждение `.env` до начала установки**: перед запуском `apt-get`/`brew` и копированием файлов окно поочередно запрашивает подтверждение `.env` только для пакетов без сохраненного пресета (кнопка **`✅ Принять .env`** заблокирована при пустых `[❗ ОБЯЗАТЕЛЬНО]`, кнопка **`✖ Отмена`** прерывает установку до изменений в системе).
     - **Живой индикатор и логи с временем**: каждая строка лога снабжается временем `[HH:MM:SS]`, логи очищаются при каждой новой установке, а во время обновления кэша/установки системных пакетов работает неблокирующий Брайль-спиннер с таймером `[MM:SS]`.
     - **Внутреннее хранилище пресетов**: редактирование `.env` в TUI сохраняет пресет в `DE_LOCAL_ENV_DIR`, не изменяя репозиторий пакетов, а для уже установленных пакетов предлагает кнопку **`🚀 Сохранить и применить в системный .env`**.
4. **Универсальная поддержка русских хоткеев (`RU <-> EN`)**:
   - Двойное нажатие **`q-q`** или **`й-й`** в течение 1 секунды — выход из TUI.
   - Клавиша **`e`** или **`у`** — открытие компактного редактора `.env` для выбранного пакета.

---

## 🌐 Веб-модуль для панели `de-web` (`web/` и `web-src/`)

Начиная с версии `3.1.0`, `deploy-engine` включает нативный веб-модуль (`"type": "web"` в `manifest.json`, устанавливается в `/opt/de_deploy-engine/web`), реализующий функциональность TUI и расширенные инструменты оркестрации прямо в панели `de-web`:

- **Среды выполнения**: локальный хост (`Live`), песочница (`Sandbox`: `debian`, `ubuntu`, `alpine`, `arch`, `fedora`, `macos`) и `Dry-Run`.
- **Дерево пакетов и план**: выбор действий (`install`, `reinstall`, `upgrade`, `uninstall`), точечное обновление отдельных юнитов (`web`, `files`, `unit`, `script`, `env`, `symlink` + опция `--with-hooks`), резервное копирование и восстановление, обновление базы `deploy-packages` (`git pull --ff-only` + `scan`).
- **Инспектор и мастер `.env`**: просмотр развернутых значений (`config <pkg> --show` с маскированием секретов и ACL-разрешением `env.reveal`), редактирование пресетов/системного `.env` и обязательный мастер подтверждения `.env` до запуска задачи (с поддержкой `#GEN:...#`, `#AUTO#`, `#SKIP#`).
- **Фоновые задачи и аудит**: выполнение плана в отдельном процессе (`web/job_worker.py`), live-потоковые логи (общая вкладка + вкладки по пакетам), безопасная отмена через `SIGINT` с атомарным `LIFO`-откатом (`TransactionManager`), блокировка параллельных live-задач и постоянная история запусков (`/var/lib/de_deploy-engine/web_jobs`).
- **ACL-модель (`web/web.json`, `schema_version: 2`)**: права `view`, `plan.execute`, `sandbox.run`, `env.read`, `env.write`, `env.reveal`, `service.control`, `backup.manage`, `repo.sync`, `jobs.cancel`, `logs.read` (роль `admin: ["*"]`, роль `operator: ["view", "sandbox.run", "env.read", "logs.read"]`).
- **Сборка фронтенда**:
  ```bash
  node deploy-packages/_devkit/build-module.mjs deploy-engine
  ```

---

## 🔑 Команды и ключи запуска CLI / TUI

### Позиционные команды (`pos_args`)

| Команда | Назначение |
| :--- | :--- |
| *(без команды)* / `tui` | Запуск интерактивного трехколоночного TUI-интерфейса |
| `install <пакет\|пакет:юнит...>` | Транзакционная установка пакетов (или точечное обновление юнитов) |
| `reinstall <пакет\|пакет:юнит...>` | Переустановка пакетов (или точечное обновление отдельных юнитов) с сохранением `data` и `.env` |
| `upgrade [пакет\|all]` | SemVer-обновление только устаревших установленных пакетов с автобэкапом |
| `uninstall <пакет...>` | Удаление пакетов с авто-остановкой служб (сохраняет `data` и `.env` без `--purge`) |
| `config <пакет> [--preset] [--show] [--reveal] [--apply] [--no-apply]` | Редактирование `.env`, просмотр развернутых значений (`--show`) или live-применение с выполнением `on_env_change` (`--apply`) |
| `backup <пакет\|all>` | Создание архива резервной копии данных и `.env` пакета |
| `restore <пакет\|all> [N]` | Восстановление данных и `.env` пакета из архива бэкапа |
| `list` | Вывод таблицы (или JSON) установленных пакетов с индикацией SemVer-обновлений |
| `info <пакет...>` | Подробная информация о пакете, версии, статусе обновления, категории и путях файлов |
| `completion [commands\|packages\|installed]` | Вывод подсказок для автодополнения Zsh/Bash в формате `имя:описание` |
| `scan` | Принудительное пересканирование директорий пакетов и обновление `packages.json` |
| `repo <add\|list\|remove\|build>` | Управление подключёнными репозиториями (`repos.json`) и генерация статического `index.json` |
| `update` | Обновление кэшированных индексов `index.json` всех включённых репозиториев (с поддержкой `ETag`) |
| `event <emit\|list\|subscribe\|unsubscribe\|enable\|disable\|sync>` | Управление единой шиной событий и ручными/манифестными подписками |
| `version` | Вывод текущей версии Deploy Engine |
| `help` | Вывод справки по командам и ключам запуска |

### Ключи (флаги) запуска

| Ключ | Аргумент | Описание |
| :--- | :--- | :--- |
| `--version`, `-V` | — | Вывести текущую версию Deploy Engine и выйти |
| `--tui`, `-u` | — | Принудительно открыть интерактивный TUI-интерфейс |
| `--info`, `-i` | `[ПАКЕТ]` | Показать описание пакета, статус и пути установки |
| `--preset` | — | Открыть/показать/применить файл предустановки из внутреннего хранилища (для команды `config`) |
| `--show` | — | Показать таблицу (или JSON) развернутых значений `.env` с учетом `#AUTO#` и источников (для `config`) |
| `--reveal` | — | Показать секретные значения без маскирования (используется вместе с `config --show`) |
| `--apply` | — | Применить `.env` в систему и выполнить политику `on_env_change` без переустановки пакета (для `config`) |
| `--no-apply` | — | Отключить предложение применить изменения и перезапустить службу после закрытия редактора (`config`) |
| `--tag` | `<ТЕГ>` | Тег GitHub Release (по умолчанию `repo`, поддерживает специальное значение `latest` для последнего стабильного релиза `/releases/latest`; используется в `repo add` и `repo build`) |
| `--priority` | `<ЧИСЛО>` | Приоритет (для `repo add` — по умолчанию `100`, выше приоритет при равенстве SemVer; для `event subscribe` — порядок запуска, по умолчанию `50`, меньше = раньше) |
| `--token-env` | `<VAR>` | Имя переменной окружения с токеном доступа (для приватных GitHub/HTTP репозиториев; для GitHub при пустой ENV автоматически используется `git credential fill`, сам токен в `repos.json` не сохраняется) |
| `--base-url` | `<URL>` | Базовый URL для генерации ссылок в `index.json` (для `repo build`) |
| `--data` | `<JSON>` | JSON-полезная нагрузка события (для `event emit`, передаётся подписчикам в `DE_EVENT_DATA`) |
| `--source` | `<ПАКЕТ>` | Имя пакета-источника события (для `event emit`, передаётся в `DE_EVENT_SOURCE`) |
| `--strict` | — | Возвращать ненулевой код возврата при ошибке любого подписчика (для `event emit`) |
| `--cmd` | `<КОМАНДА>` | Команда обработчика события без `rm` (для `event subscribe`) |
| `--id` | `<ID>` | Пользовательский идентификатор подписки (для `event subscribe`) |
| `--package` | `<ПАКЕТ>` | Имя владельца подписки (для `event subscribe`, по умолчанию `manual`) |
| `--timeout` | `<СЕК>` | Таймаут выполнения обработчика события в секундах (по умолчанию `120`) |
| `--only` | `<ЮНИТЫ>` | Точечное обновление перечисленных через запятую юнитов (`--only web,files`) |
| `--unit-type` | `<ТИП>` | Точечное обновление юнитов указанного типа (`web`, `file`, `script`, `unit`, `env`, `data`, `symlink`) |
| `--with-hooks` | — | Выполнять `post_install` хуки также при точечном обновлении отдельных юнитов |
| `--manifest`, `-m` | `<ПУТЬ>` | Путь к `manifest.json`, архиву `.depkg`/`.tar.gz` или корневой папке дерева пакетов |
| `--packages-dir`, `-d` | `<ПУТЬ>` | Путь к папке-источнику дерева пакетов |
| `--comment`, `-c` | `<ТЕКСТ>` | Комментарий к создаваемому бэкапу (для команды `backup`) |
| `--backup`, `-b` | `<СЕЛЕКТОР>` | Номер (`1`, `2`...), метка времени или имя архива для команды `restore` |
| `--list`, `-l` | — | Показать список доступных резервных копий (для `backup` и `restore`) |
| `--sandbox` | `[ОС]` | Тестовый режим песочницы (`debian`, `ubuntu`, `alpine`, `arch`, `fedora`, `macos`) |
| `--sandbox-dir` | `<ПУТЬ>` | Путь к директории локальной песочницы (по умолчанию `./.de_sandbox`) |
| `--dry-run`, `-n` | — | Симуляция выполнения операций без модификации файловой системы |
| `--purge` | — | Полное удаление каталогов `ENV` и `Data` при удалении пакета (`uninstall`) |
| `--clean-env` | — | Сброс переменных окружения `.env` к заводским значениям из шаблона при установке |
| `--rescan` | — | Принудительный переобход директорий пакетов и обновление кэша `packages.json` |
| `--remote`, `-r` | `<ХОСТ>` | Выполнение команды или TUI на удаленном сервере по SSH (`[user@]host[:port]`) |
| `--remote-dir` | `<ПУТЬ>` | Путь к `deploy-engine` на удаленном сервере (по умолчанию `/opt/de_deploy-engine`) |
| `--config` | `<ФАЙЛ>` | Путь к пользовательскому `.env`-файлу конфигурации самого движка |
| `--yes`, `-y` | — | Неинтерактивный режим CLI (автогенерация `#GEN#`, дефолты `.env`, хуки с `rm` выполняются под защитой PATH-обёртки) |
| `--json` | — | Вывод результатов (`list`, `info`, `config --show/--apply`, `repo`, `update`, `upgrade`, `version`, `backup`, `restore`) в формате JSON |
| `--verbose`, `-v` | — | Подробный отладочный вывод всех файловых и системных операций |

---

## 🌐 Переменные окружения (ENV)

Конфигурация движка загружается иерархически (`lib/config.py`):
`os.environ` -> `--config <файл>` / `DE_CONFIG_PATH` -> `/etc/default/de_deploy-engine/deploy-engine.env` -> `files/app.env` -> встроенные значения по умолчанию.

| Переменная ENV | Значение по умолчанию (system / local) | Описание |
| :--- | :--- | :--- |
| `DE_CONFIG_PATH` | `""` | Путь к кастомному файлу конфигурации движка (альтернатива ключу `--config`) |
| `DE_NONINTERACTIVE` | `""` (`1` / `true`) | Отключение интерактивных запросов `/dev/tty` в CLI (аналог флага `--yes`) |
| `DE_DATA_DIR` | `/var/lib/de_deploy-engine` | Базовый каталог данных установленного в систему движка |
| `DE_PACKAGES_DIR` | `/var/lib/de_deploy-engine/packages` (или `./packages`) | Каталог поиска пакетов по умолчанию |
| `DE_PACKAGES_CACHE` | `/var/lib/de_deploy-engine/packages.json` (или `./packages.json`) | Путь к файлу кэша проиндексированных манифестов |
| `DE_LOCAL_ENV_DIR` | `/var/lib/de_deploy-engine/env` (или `./env`) | Каталог сохранения пользовательских пресетов `.env` (`<pkg>.env`) |
| `DE_BACKUP_DIR` | `/var/lib/de_deploy-engine/backup` (или `./backup`) | Каталог хранения архивов резервных копий пакетов |
| `DE_REMOTE_ENGINE_DIR` | `/opt/de_deploy-engine` | Путь к установленному `deploy-engine` на удаленном сервере для режима `--remote` |
| `DE_SYS_BIN` | `#AUTO#` (`/usr/local/bin` / `/opt/homebrew/bin` / `~/.local/bin`) | Системный каталог для исполняемых скриптов и симлинков |
| `DE_SYS_SYSTEMD` | `#AUTO#` (`/etc/systemd/system` / `/Library/LaunchDaemons` / `~/Library/LaunchAgents`) | Системный каталог для юнитов служб (`systemd` / `launchd`) |
| `DE_ENV_PATH` | `#AUTO#` (`/etc/default` / `~/.config/deploy-engine/default`) | Базовый каталог для хранения `.env` пакетов (`de_<pkg>/`) |
| `DE_STATE_DIR` | `#AUTO#` (`/var/lib` / `~/.local/state/deploy-engine`) | Базовый каталог для постоянных данных пакетов (`de_<pkg>/`) |
| `DE_OPT_DIR` | `#AUTO#` (`/opt` / `~/.local/opt`) | Базовый каталог для рабочих файлов пакетов (`de_<pkg>/`) |
| `DE_VENV_PATH` | `#AUTO#` (`{{OPT_DIR}}/de_deploy-engine/venv`) | Путь к общему виртуальному окружению Python для TUI (`Textual`) и `python_packages` |
| `DE_REPOS_FILE` | `/var/lib/de_deploy-engine/repos.json` | Путь к файлу конфигурации подключённых репозиториев |
| `DE_REPOS_CACHE_DIR` | `/var/cache/de_deploy-engine/repos` | Каталог кэширования `index.json`, `ETag` и скачанных `.depkg` |
| `DE_GITHUB_API_BASE` | `https://api.github.com` | Переопределение базового URL GitHub Releases API (для GitHub Enterprise / тестов) |
| `DE_GITHUB_WEB_BASE` | `https://github.com` | Переопределение базового URL прямых загрузок GitHub Releases |
| `DE_DISABLE_GIT_CREDENTIAL` | `""` (`1` / `true`) | Отключить автоматическое получение GitHub-токена через `git credential fill` (использовать только явный `ENV[token_env]`) |
| `DE_EVENT_DEPTH` | `0` *(служебная)* | Текущая глубина каскадного вызова шины событий (защита от циклов, максимум `3`) |

---

## 🚀 Примеры использования

```bash
# Запуск интерактивного TUI
python3 deploy-engine/files/main.py
python3 deploy-engine/files/main.py ./deploy-packages --sandbox macos

# Сканирование базы пакетов и инспекция
python3 deploy-engine/files/main.py scan -d ./deploy-packages
python3 deploy-engine/files/main.py list
python3 deploy-engine/files/main.py info local-tools/ssh-profile

# Установка из папки или напрямую из архива .depkg / .tar.gz
sudo python3 deploy-engine/files/main.py install local-tools/server-bootstrap --yes
sudo python3 deploy-engine/files/main.py install ./my-service-1.2.0.depkg

# Применение .env без переустановки и перезапуск службы
sudo python3 deploy-engine/files/main.py config my-service --apply
sudo python3 deploy-engine/files/main.py config my-service --preset --apply

# Работа с репозиториями и GitHub Releases (включая самообновление deploy-engine)
deploy-engine repo build ./dist --base-url https://packages.example.com
deploy-engine repo add official github:org/deploy-packages --tag repo --token-env DE_GITHUB_TOKEN --priority 100
deploy-engine repo add engine github:org/deploy-engine --tag latest --priority 100
deploy-engine update
sudo deploy-engine install official/my-service
sudo deploy-engine upgrade deploy-engine

# Резервное копирование и восстановление
python3 deploy-engine/files/main.py backup all -c "Перед обновлением"
python3 deploy-engine/files/main.py backup --list
sudo python3 deploy-engine/files/main.py restore my-service 1

# Единая шина событий (подписки и публикация)
deploy-engine event list
deploy-engine event subscribe 'vpn.*' --id audit-vpn --cmd 'logger -t de-event "$DE_EVENT_NAME"' --priority 90
deploy-engine event emit vpn.peer_added --source setup-awg --data '{"peer":"client1"}'
deploy-engine event disable audit-vpn
deploy-engine event sync

# Удаленное управление по SSH (CLI и Remote TUI)
python3 deploy-engine/files/main.py list --remote admin@10.0.0.5
python3 deploy-engine/files/main.py --tui --remote admin@10.0.0.5
```

---

## 🧪 Тестирование

```bash
python3 -m unittest discover -s deploy-engine/tests -v
```

---

## 📄 Лицензия

Проект распространяется под открытой лицензией Apache 2.0. Подробности в файле [LICENSE](LICENSE).
