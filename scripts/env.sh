#!/usr/bin/env bash
# =============================================================================
#  Alyvion Core — настройка окружения.
#
#  Использование:
#      source scripts/env.sh
#
#  Скрипт определяет каталоги проекта, находит виртуальное окружение Python
#  и выбирает движок базы данных. Переменные можно задать ДО подключения —
#  скрипт их не перезапишет.
#
#  Примеры:
#      source scripts/env.sh                       # SQLite (по умолчанию)
#      ALYVION_DB_BACKEND=postgres source scripts/env.sh
#      ALYVION_GRPC_PORT=6050 source scripts/env.sh
# =============================================================================

# Каталог Core (alyvion-core) — в нём лежат пакет, скрипты, журналы и база.
ALYVION_CORE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ALYVION_CORE_ROOT

# Каталог всего проекта (alyvion-core + alyvion-agent + alyvion-shared).
ALYVION_PROJECT_ROOT="$(cd "$ALYVION_CORE_ROOT/.." && pwd)"
export ALYVION_PROJECT_ROOT

# --- Виртуальное окружение Python -------------------------------------------
#
# Окружение ищется в двух местах: сначала внутри Core, затем в корне проекта.
# Так скрипт работает и когда venv создан рядом с пакетом, и когда он общий
# на весь проект.
ALYVION_VENV=""
for candidate in "$ALYVION_CORE_ROOT/.venv" "$ALYVION_PROJECT_ROOT/.venv"; do
    if [ -x "$candidate/bin/python" ]; then
        ALYVION_VENV="$candidate"
        break
    fi
done

if [ -n "$ALYVION_VENV" ]; then
    export ALYVION_VENV
    # Активация нужна, чтобы команды `python` и `pip` указывали на окружение
    # проекта, а не на системные. Без этого `python -m alyvion` возьмёт
    # системный интерпретатор, где зависимостей нет.
    # shellcheck disable=SC1091
    source "$ALYVION_VENV/bin/activate"
    export ALYVION_PYTHON="$ALYVION_VENV/bin/python"
else
    export ALYVION_PYTHON="${ALYVION_PYTHON:-python3}"
fi

# --- Движок базы данных ------------------------------------------------------
#
# По умолчанию SQLite: стенд должен запускаться одной командой на любой
# машине, без установленного сервера СУБД.
export ALYVION_DB_BACKEND="${ALYVION_DB_BACKEND:-sqlite}"

if [ "$ALYVION_DB_BACKEND" = "postgres" ]; then
    # Строка подключения в формате libpq. Пароль можно не указывать,
    # если настроена trust-аутентификация или файл .pgpass.
    export ALYVION_DATABASE_URL="${ALYVION_DATABASE_URL:-host=127.0.0.1 port=5432 dbname=alyvion user=alyvion password=alyvion}"
fi

# --- Rust (для сборки агента) ------------------------------------------------
#
# Core на Python не требует Rust. Переменная выставляется, только если
# в проекте есть локальный набор инструментов: он используется при сборке
# агента, и удобно, чтобы окружение было общим.
if [ -d "$ALYVION_PROJECT_ROOT/.toolchain/cargo" ]; then
    export CARGO_HOME="${CARGO_HOME:-$ALYVION_PROJECT_ROOT/.toolchain/cargo}"
fi

# Офлайн-режим cargo. По умолчанию ВЫКЛЮЧЕН, и это осознанно.
#
# Офлайн-режим не ускоряет сборку: cargo и так берёт уже скачанное из кэша
# и не перекачивает повторно. Зато он ломает сборку на машине, где нужного
# крейта в кэше нет: сообщение говорит о неудачной загрузке, а не о запрете
# сети, и причину не видно. Включайте только при сборке без сети:
#     ALYVION_OFFLINE=1 source scripts/env.sh
if [ "${ALYVION_OFFLINE:-0}" = "1" ]; then
    export CARGO_NET_OFFLINE=true
else
    export CARGO_NET_OFFLINE=false
fi

# --- Итог --------------------------------------------------------------------
echo "Alyvion Core — окружение"
echo "  ALYVION_CORE_ROOT    = $ALYVION_CORE_ROOT"
echo "  ALYVION_PROJECT_ROOT = $ALYVION_PROJECT_ROOT"
echo "  Python               = $ALYVION_PYTHON"
if [ -n "$ALYVION_VENV" ]; then
    echo "  Окружение            = $ALYVION_VENV"
else
    echo "  Окружение            = НЕ НАЙДЕНО, создайте: python -m venv .venv"
fi
echo "  База данных          = $ALYVION_DB_BACKEND"
if [ "$ALYVION_DB_BACKEND" = "postgres" ]; then
    # Пароль в вывод не попадает.
    echo "  Подключение          = $(echo "$ALYVION_DATABASE_URL" | sed 's/password=[^ ]*/password=***/')"
fi
