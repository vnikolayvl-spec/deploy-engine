#!/usr/bin/env bash
# ==============================================================================
# deploy-ui.sh: Системный TUI лаунчер для пакета deploy-engine
# ==============================================================================
set -euo pipefail

RED='\033[0;31m'
NC='\033[0m'

ENV_FILE="/etc/default/de_deploy-engine/deploy-engine.env"
FILES_DIR="/opt/de_deploy-engine/files"

# Если скрипт запущен локально из каталога пакета/архива (рядом есть ../files/main.py),
# приоритетно используем локальное ядро для корректного самообновления поверх старой версии.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${SCRIPT_DIR}/../files/main.py" ]; then
    FILES_DIR="$(cd "${SCRIPT_DIR}/../files" && pwd)"
fi

if [ ! -f "$ENV_FILE" ] && [ -f "${FILES_DIR}/app.env" ]; then
    ENV_FILE="${FILES_DIR}/app.env"
elif [ ! -f "$ENV_FILE" ] && [ -f "${SCRIPT_DIR}/../deploy.env" ]; then
    ENV_FILE="${SCRIPT_DIR}/../deploy.env"
fi

if [ -e "${FILES_DIR}/main.py" ] && [ ! -r "${FILES_DIR}/main.py" ]; then
    echo -e "${RED}❌ Ошибка доступа к ${FILES_DIR}/main.py (Permission denied).${NC}" >&2
    echo -e "👉 Выполните: sudo chmod -R a+rX /opt/de_deploy-engine && sudo xattr -rc /opt/de_deploy-engine 2>/dev/null || true" >&2
    exit 1
fi

PYTHON_BIN=""
for VENV_CAND in "${DE_VENV_PATH:-}" "${FILES_DIR}/../venv" "${FILES_DIR}/../.venv"; do
    if [ -n "$VENV_CAND" ] && [ "$VENV_CAND" != "#AUTO#" ]; then
        if [ -x "${VENV_CAND}/bin/python3" ]; then
            PYTHON_BIN="${VENV_CAND}/bin/python3"
            break
        elif [ -x "${VENV_CAND}/bin/python" ]; then
            PYTHON_BIN="${VENV_CAND}/bin/python"
            break
        fi
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    if ! command -v python3 >/dev/null 2>&1; then
        echo -e "${RED}❌ Ошибка: python3 не найден в системе. Установите python3.${NC}" >&2
        exit 1
    fi
    PYTHON_BIN="python3"
fi

export DE_CONFIG_PATH="${DE_CONFIG_PATH:-$ENV_FILE}"
exec "$PYTHON_BIN" "${FILES_DIR}/main.py" --tui "$@"
