#!/usr/bin/env bash
# =============================================================================
#  Alyvion Core — запуск одной командой.
#
#  Запускать из каталога alyvion-core:
#      ./scripts/run.sh
#
#  Core — ОДИН процесс, и это осознанное решение. В прежней версии на .NET
#  их было два (сервер приёма данных и веб-консоль), связанные через общую
#  базу. Из этого следовало, что реестр подключений живёт в памяти одного
#  процесса, а консоль — в другом, где он всегда пуст: панель не могла
#  отличить «узел отключён» от «канал открыт, но не в моём процессе»,
#  и для отправки команд приходилось держать фоновую службу, опрашивающую
#  базу. Здесь этого нет: приём данных и панель делят один реестр.
#
#  Что поднимается:
#      * gRPC-сервер (порт 5050) — сюда подключаются агенты;
#      * панель оператора (порт 5080) — интерфейс.
#
#  Использование:
#      ./scripts/run.sh                 # Core
#      ./scripts/run.sh --with-agent    # Core + локальный Rust-агент
#      ./scripts/run.sh --agent-only    # только агент (Core уже запущен)
#      ./scripts/run.sh --postgres      # Core на PostgreSQL (нужен сервер)
#      ./scripts/run.sh --install       # установить зависимости и запустить
#
#  Остановка — Ctrl+C.
#
#  Для Windows используйте scripts\run.ps1 (PowerShell).
# =============================================================================

set -euo pipefail

CORE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT_ROOT="$(cd "$CORE_ROOT/.." && pwd)"

# --- Параметры --------------------------------------------------------------
GRPC_PORT="${ALYVION_GRPC_PORT:-5050}"
WEB_PORT="${ALYVION_WEB_PORT:-5080}"

WITH_AGENT=0
AGENT_ONLY=0
DO_INSTALL=0
DB_BACKEND="${ALYVION_DB_BACKEND:-sqlite}"

usage() {
    sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
}

while [ $# -gt 0 ]; do
    case "$1" in
        --with-agent) WITH_AGENT=1 ;;
        --agent-only) AGENT_ONLY=1 ;;
        --postgres)   DB_BACKEND="postgres" ;;
        --sqlite)     DB_BACKEND="sqlite" ;;
        --install)    DO_INSTALL=1 ;;
        -h|--help)    usage ;;
        *) echo "неизвестный параметр: $1 (см. --help)" >&2; exit 2 ;;
    esac
    shift
done

export ALYVION_DB_BACKEND="$DB_BACKEND"
export ALYVION_GRPC_PORT="$GRPC_PORT"
export ALYVION_WEB_PORT="$WEB_PORT"

# --- Окружение --------------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/env.sh"

PYTHON="${ALYVION_PYTHON:-python3}"

# --- Проверка портов --------------------------------------------------------
require_free_port() {
    local port="$1" name="$2"
    if command -v ss >/dev/null 2>&1; then
        if ss -ltn 2>/dev/null | grep -q ":${port}[[:space:]]"; then
            echo "Порт $port занят, а нужен для «$name»." >&2
            if [ "$port" = "$GRPC_PORT" ]; then
                echo "  Другой порт: ALYVION_GRPC_PORT=$((port + 1)) ./scripts/run.sh" >&2
            else
                echo "  Другой порт: ALYVION_WEB_PORT=$((port + 1)) ./scripts/run.sh" >&2
            fi
            return 1
        fi
    fi
    return 0
}

# --- Зависимости ------------------------------------------------------------
if [ ! -d "$CORE_ROOT/.venv" ] || [ "$DO_INSTALL" = "1" ]; then
    if [ ! -d "$CORE_ROOT/.venv" ]; then
        echo "Виртуальное окружение не найдено, создаю…"
        "$PYTHON" -m venv "$CORE_ROOT/.venv"
        # shellcheck disable=SC1091
        source "$CORE_ROOT/.venv/bin/activate"
        PYTHON="$CORE_ROOT/.venv/bin/python"
    fi

    if [ "$DO_INSTALL" = "1" ]; then
        echo "Установка зависимостей…"
        "$PYTHON" -m pip install --quiet --upgrade pip
        "$PYTHON" -m pip install --quiet -r "$CORE_ROOT/requirements.txt"
        if [ "$DB_BACKEND" = "postgres" ]; then
            "$PYTHON" -m pip install --quiet -r "$CORE_ROOT/requirements-postgres.txt"
        fi
    fi
fi

# --- Агент ------------------------------------------------------------------
AGENT_BIN="$PROJECT_ROOT/alyvion-agent/target/release/alyvion-agent"
[ -x "$AGENT_BIN" ] || AGENT_BIN="$PROJECT_ROOT/alyvion-agent/target/debug/alyvion-agent"

echo "=============================================================================="
echo " Alyvion Core"
echo "   хранилище      : $DB_BACKEND"
echo "   приём данных   : http://0.0.0.0:$GRPC_PORT  (gRPC, HTTP/2)"
echo "   панель         : http://localhost:$WEB_PORT"
echo "=============================================================================="

if [ "$AGENT_ONLY" = "1" ]; then
    if [ ! -x "$AGENT_BIN" ]; then
        echo "Агент не собран: $AGENT_BIN" >&2
        echo "Соберите его:  cd alyvion-agent && cargo build --release" >&2
        exit 1
    fi
    echo "Запуск агента: $AGENT_BIN"
    cd "$PROJECT_ROOT/alyvion-agent"
    ALYVION_CORE_URL="http://127.0.0.1:$GRPC_PORT" exec "$AGENT_BIN"
fi

require_free_port "$GRPC_PORT" "приём данных"
require_free_port "$WEB_PORT" "панель"

# --- Запуск -----------------------------------------------------------------
#
# Агент запускается в фоне только по явному запросу --with-agent. Core
# завершается по Ctrl+C, и вместе с ним должен завершиться агент, поэтому
# его идентификатор запоминается и снимается при выходе.
AGENT_PID=""
cleanup() {
    if [ -n "$AGENT_PID" ] && kill -0 "$AGENT_PID" 2>/dev/null; then
        echo
        echo "Остановка агента…"
        kill "$AGENT_PID" 2>/dev/null || true
        wait "$AGENT_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

if [ "$WITH_AGENT" = "1" ]; then
    if [ ! -x "$AGENT_BIN" ]; then
        echo "Агент не собран: $AGENT_BIN" >&2
        echo "Соберите его:  cd alyvion-agent && cargo build --release" >&2
        exit 1
    fi
    echo "Запуск локального агента…"
    (
        cd "$PROJECT_ROOT/alyvion-agent"
        ALYVION_CORE_URL="http://127.0.0.1:$GRPC_PORT" exec "$AGENT_BIN"
    ) &
    AGENT_PID=$!
fi

cd "$CORE_ROOT"
exec "$PYTHON" -m alyvion
