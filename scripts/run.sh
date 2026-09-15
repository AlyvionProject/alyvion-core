#!/usr/bin/env bash
# =============================================================================
#  Alyvion — запуск Core одной командой.
#
#  Запускать из каталога alyvion-core:
#      ./scripts/run.sh
#
#  Core состоит из ДВУХ процессов, и это не случайность:
#
#    1. Alyvion.Core.EventCollector — сервер приёма данных (порт 5050).
#       Принимает подключения агентов, телеметрию и события ИБ.
#
#    2. Alyvion.Core.WebConsole   — консоль оператора (порт 5080).
#       Веб-интерфейс мониторинга и реагирования.
#
#  Процессы разделены намеренно. Приём данных от множества агентов и отрисовка
#  интерфейса имеют разный профиль нагрузки; разделение позволяет
#  перезапускать консоль без разрыва соединений агентов и наоборот,
#  а также разносить их на разные машины.
#
#  Оба процесса используют ОДНУ базу данных
#  (alyvion-core/data/alyvion.db), поэтому консоль сразу видит всё,
#  что принял сервер приёма.
#
#  Использование:
#      ./scripts/run.sh                 # Core: приём + консоль
#      ./scripts/run.sh --with-agent    # Core + локальный Rust-агент
#      ./scripts/run.sh --no-build      # без пересборки (быстрее)
#      ./scripts/run.sh --agent-only    # только агент (Core уже запущен)
#
#  Остановка — Ctrl+C: оба процесса завершаются согласованно.
#
#  Для Windows используйте scripts\run.ps1 (PowerShell).
# =============================================================================

set -euo pipefail

# Каталог Core: скрипт лежит в alyvion-core/scripts, поэтому поднимаемся
# на уровень выше. Именно здесь находятся решение, журналы и база данных.
CORE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT_ROOT="$(cd "$CORE_ROOT/.." && pwd)"

# --- Параметры --------------------------------------------------------------
GRPC_PORT="${ALYVION_GRPC_PORT:-5050}"
WEB_PORT="${ALYVION_WEB_PORT:-5080}"
LOG_DIR="$CORE_ROOT/logs"
DATA_DIR="$CORE_ROOT/data"

DO_BUILD=1
WITH_AGENT=0
AGENT_ONLY=0

for arg in "$@"; do
    case "$arg" in
        --build)       DO_BUILD=1 ;;
        --no-build)    DO_BUILD=0 ;;
        --with-agent)  WITH_AGENT=1 ;;
        --agent-only)  AGENT_ONLY=1; WITH_AGENT=1; DO_BUILD=0 ;;
        -h|--help)     sed -n '2,31p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Неизвестный параметр: $arg (см. --help)" >&2; exit 2 ;;
    esac
done

# --- Окружение сборки -------------------------------------------------------
# shellcheck source=env.sh
source "$CORE_ROOT/scripts/env.sh" >/dev/null

mkdir -p "$LOG_DIR" "$DATA_DIR"

# «Шумные» журналы ASP.NET/EF Core отключаем: иначе SQL-запросы
# занимают весь вывод и мешают читать ход работы системы.
# Дублируем настройку из appsettings.json на случай, если тот изменён.
export Logging__LogLevel__Microsoft__EntityFrameworkCore__Database__Command=Warning
export Logging__LogLevel__Microsoft__Hosting__Lifetime=Warning
export Logging__LogLevel__Microsoft__AspNetCore=Warning

COLLECTOR_PID=""
CONSOLE_PID=""
AGENT_PID=""
TAIL_PIDS=()

# --- Остановка --------------------------------------------------------------
# Завершаем дочерние процессы по Ctrl+C и не оставляем занятых портов.
cleanup() {
    local code=$?
    trap - INT TERM EXIT

    echo
    echo "Остановка Alyvion..."

    # Сначала вежливо (SIGTERM): приложение успевает закрыть соединения
    # и корректно освободить базу данных.
    for pid in "$AGENT_PID" "$CONSOLE_PID" "$COLLECTOR_PID"; do
        [ -n "$pid" ] && kill -TERM "$pid" 2>/dev/null || true
    done

    for pid in "${TAIL_PIDS[@]:-}"; do
        [ -n "$pid" ] && kill -TERM "$pid" 2>/dev/null || true
    done

    # Даём до 8 секунд на штатное завершение.
    for _ in $(seq 1 16); do
        local alive=0
        for pid in "$AGENT_PID" "$CONSOLE_PID" "$COLLECTOR_PID"; do
            if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then alive=1; fi
        done
        [ "$alive" -eq 0 ] && break
        sleep 0.5
    done

    # Кто не успел — завершаем принудительно.
    for pid in "$AGENT_PID" "$CONSOLE_PID" "$COLLECTOR_PID"; do
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            kill -KILL "$pid" 2>/dev/null || true
        fi
    done

    wait 2>/dev/null || true
    echo "Alyvion остановлен."
    exit "$code"
}
trap cleanup INT TERM EXIT

# --- Проверка портов --------------------------------------------------------
port_busy() {
    (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null && { exec 3>&- 2>/dev/null; return 0; }
    return 1
}

require_free_port() {
    if port_busy "$1"; then
        echo "ОШИБКА: порт $1 уже занят." >&2
        if [ "$1" = "$GRPC_PORT" ]; then
            echo "  Другой порт:  ALYVION_GRPC_PORT=5051 ./scripts/run.sh" >&2
        else
            echo "  Другой порт:  ALYVION_WEB_PORT=5081 ./scripts/run.sh" >&2
        fi
        echo "  Или остановите прежний запуск (Ctrl+C в его окне)." >&2
        exit 1
    fi
}

# --- Сборка -----------------------------------------------------------------
COLLECTOR_DLL="$CORE_ROOT/Alyvion.Core.EventCollector/bin/Debug/net10.0/Alyvion.Core.EventCollector.dll"
CONSOLE_DLL="$CORE_ROOT/Alyvion.Core.WebConsole/bin/Debug/net10.0/Alyvion.Core.WebConsole.dll"

if [ "$DO_BUILD" -eq 1 ]; then
    echo "Сборка Core (.NET)..."
    dotnet build "$CORE_ROOT/AlyvionCore.sln" -v q --nologo
    echo "Сборка завершена."
fi

if [ "$AGENT_ONLY" -eq 0 ]; then
    for dll in "$COLLECTOR_DLL" "$CONSOLE_DLL"; do
        if [ ! -f "$dll" ]; then
            echo "ОШИБКА: не найдена сборка $dll" >&2
            echo "Запустите без --no-build, чтобы собрать проект." >&2
            exit 1
        fi
    done

    require_free_port "$GRPC_PORT"
    require_free_port "$WEB_PORT"
fi

# --- Показ журналов ---------------------------------------------------------
# Каждый процесс пишет в свой файл; tail -F транслирует его на экран
# с цветной пометкой источника, поэтому вывод двух процессов не путается.
start_tail() {
    local tag="$1" color="$2" file="$3"
    tail -F -n +1 "$file" 2>/dev/null \
        | awk -v tag="$tag" -v c="$color" \
              '{ printf "\033[%sm%-9s\033[0m | %s\n", c, tag, $0; fflush() }' &
    TAIL_PIDS+=("$!")
}

# --- Запуск -----------------------------------------------------------------
echo "=============================================================="
echo "  Alyvion — распределённая система защиты информации"
echo "=============================================================="
echo "  Приём данных (gRPC) : http://0.0.0.0:$GRPC_PORT"
echo "  Консоль оператора   : http://localhost:$WEB_PORT"
echo "  Журналы             : $LOG_DIR"
echo "  База данных         : $DATA_DIR/alyvion.db"
echo "=============================================================="
echo

if [ "$AGENT_ONLY" -eq 0 ]; then
    # 1. Сервер приёма данных.
    : > "$LOG_DIR/collector.log"
    (
        cd "$CORE_ROOT/Alyvion.Core.EventCollector"
        exec env ASPNETCORE_URLS="http://0.0.0.0:$GRPC_PORT" \
                 Alyvion__GrpcPort="$GRPC_PORT" \
                 dotnet "$COLLECTOR_DLL"
    ) > "$LOG_DIR/collector.log" 2>&1 &
    COLLECTOR_PID=$!

    # 2. Консоль оператора. Пауза нужна, чтобы сервер приёма успел
    #    применить миграции до старта второй миграции из консоли:
    #    иначе SQLite может отдать блокировку не тому процессу.
    sleep 4

    : > "$LOG_DIR/console.log"
    (
        cd "$CORE_ROOT/Alyvion.Core.WebConsole"
        # ASPNETCORE_ENVIRONMENT=Development обязателен для консоли.
        #
        # Причина: стили и скрипт Blazor (_framework/blazor.web.js) описаны
        # манифестом статических ресурсов, а не лежат в каталоге сборки.
        # Средство запуска `dotnet run` подключает их само, а прямой запуск
        # собранной сборки — только если среда помечена как Development.
        # Без этого страницы отдаются без оформления, а скрипт Blazor
        # отвечает 404 и интерфейс не оживает.
        exec env ASPNETCORE_URLS="http://localhost:$WEB_PORT" \
                 ASPNETCORE_ENVIRONMENT=Development \
                 dotnet "$CONSOLE_DLL"
    ) > "$LOG_DIR/console.log" 2>&1 &
    CONSOLE_PID=$!

    start_tail "collector" "36" "$LOG_DIR/collector.log"
    start_tail "console"   "35" "$LOG_DIR/console.log"
fi

# 3. Опционально: локальный Rust-агент для сквозной проверки.
if [ "$WITH_AGENT" -eq 1 ]; then
    AGENT_BIN="$PROJECT_ROOT/alyvion-agent/target/debug/alyvion-agent"

    # Собираем агент, если его нет ИЛИ запрошена пересборка (--build).
    # Без этого после правки исходников запускался бы старый бинарник.
    if [ "$AGENT_ONLY" -eq 0 ] && { [ ! -x "$AGENT_BIN" ] || [ "$DO_BUILD" -eq 1 ]; }; then
        echo "Сборка агента (офлайн, из локального кэша крейтов)..."
        (cd "$PROJECT_ROOT/alyvion-agent" && cargo build)
    fi

    if [ ! -x "$AGENT_BIN" ]; then
        echo "ОШИБКА: не найден исполняемый файл агента $AGENT_BIN" >&2
        echo "Соберите его:  cd ../alyvion-agent && cargo build" >&2
        exit 1
    fi

    : > "$LOG_DIR/agent.log"
    (
        cd "$PROJECT_ROOT/alyvion-agent"
        exec env ALYVION_CORE_URL="http://127.0.0.1:$GRPC_PORT" \
                 RUST_LOG="${RUST_LOG:-info}" \
                 "$AGENT_BIN"
    ) > "$LOG_DIR/agent.log" 2>&1 &
    AGENT_PID=$!

    start_tail "agent" "33" "$LOG_DIR/agent.log"
fi

# --- Ожидание ---------------------------------------------------------------
echo "Система запущена. Для остановки нажмите Ctrl+C."
echo

# Если падает любой процесс — держать остальные смысла нет:
# cleanup согласованно остановит всех.
wait -n 2>/dev/null || wait
