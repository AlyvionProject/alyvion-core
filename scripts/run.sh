#!/usr/bin/env bash
# =============================================================================
#  Alyvion Core — запуск одной командой.
#
#  Запускать из каталога alyvion-core:
#      ./scripts/run.sh
#
#  Core — ОДИН процесс, и это осознанное решение: приём данных и панель
#  делят один реестр подключений. Если разнести их по разным процессам,
#  панель не увидит живой канал и не отличит «узел отключён» от «канал
#  открыт, но не в моём процессе», а команды пришлось бы доставлять
#  фоновой службой через базу.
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
echo "   приём данных   : https://0.0.0.0:$GRPC_PORT  (gRPC, mTLS)"
echo "   панель         : http://localhost:$WEB_PORT"
echo "=============================================================================="

DATA_DIR="${ALYVION_DATA_DIR:-$CORE_ROOT/data}"
CA_FILE="$DATA_DIR/certs/alyvion-ca.pem"
AGENT_IDENT="$PROJECT_ROOT/alyvion-agent/state/mtls/client.crt"

start_local_agent() {
    local token="${1:-}"
    local extra=()
    if [ -f "$CA_FILE" ]; then
        extra+=(--ca "$CA_FILE")
    fi
    if [ -n "$token" ]; then
        extra+=(--token "$token")
    fi
    (
        cd "$PROJECT_ROOT/alyvion-agent"
        ALYVION_CORE_URL="https://127.0.0.1:$GRPC_PORT" exec "$AGENT_BIN" "${extra[@]}"
    )
}

issue_local_token() {
    cd "$CORE_ROOT"
    "$PYTHON" - <<'PY'
import socket
from alyvion import store
aid = socket.gethostname()
if store.get_agent(aid) is None:
    _, token = store.create_node(hostname=aid, agent_id=aid)
else:
    token = store.regenerate_token(aid)
print(token)
PY
}

if [ "$AGENT_ONLY" = "1" ]; then
    if [ ! -x "$AGENT_BIN" ]; then
        echo "Агент не собран: $AGENT_BIN" >&2
        echo "Соберите его:  cd alyvion-agent && cargo build --release" >&2
        exit 1
    fi
    echo "Запуск агента: $AGENT_BIN"
    if [ -f "$AGENT_IDENT" ]; then
        start_local_agent
        exit $?
    fi
    echo "Нет клиентского сертификата. Создайте узел в панели и запустите:" >&2
    echo "  alyvion-agent --token <токен> --ca alyvion-ca.pem --core https://127.0.0.1:$GRPC_PORT" >&2
    exit 1
fi

require_free_port "$GRPC_PORT" "приём данных"
require_free_port "$WEB_PORT" "панель"

# --- Запуск -----------------------------------------------------------------
AGENT_PID=""
CORE_PID=""
cleanup() {
    if [ -n "$AGENT_PID" ] && kill -0 "$AGENT_PID" 2>/dev/null; then
        echo
        echo "Остановка агента…"
        kill "$AGENT_PID" 2>/dev/null || true
        wait "$AGENT_PID" 2>/dev/null || true
    fi
    if [ -n "$CORE_PID" ] && kill -0 "$CORE_PID" 2>/dev/null; then
        kill "$CORE_PID" 2>/dev/null || true
        wait "$CORE_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

cd "$CORE_ROOT"

if [ "$WITH_AGENT" != "1" ]; then
    exec "$PYTHON" -m alyvion
fi

if [ ! -x "$AGENT_BIN" ]; then
    echo "Агент не собран: $AGENT_BIN" >&2
    echo "Соберите его:  cd alyvion-agent && cargo build --release" >&2
    exit 1
fi

"$PYTHON" -m alyvion &
CORE_PID=$!

echo "Ожидание панели на порту $WEB_PORT…"
ready=0
for _ in $(seq 1 80); do
    if command -v curl >/dev/null 2>&1; then
        if curl -sf "http://127.0.0.1:$WEB_PORT/" >/dev/null; then
            ready=1
            break
        fi
    elif command -v ss >/dev/null 2>&1; then
        if ss -ltn 2>/dev/null | grep -q ":${WEB_PORT}[[:space:]]"; then
            ready=1
            break
        fi
    fi
    sleep 0.25
done
if [ "$ready" != "1" ]; then
    echo "Core не поднялся за отведённое время" >&2
    exit 1
fi

if [ -f "$AGENT_IDENT" ]; then
    echo "Запуск локального агента по уже выданному сертификату…"
    start_local_agent &
else
    echo "Выпуск токена зачисления для этой машины…"
    TOKEN="$(issue_local_token)"
    echo "Запуск локального агента…"
    start_local_agent "$TOKEN" &
fi
AGENT_PID=$!

wait "$CORE_PID"
