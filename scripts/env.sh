#!/usr/bin/env bash
# =============================================================================
#  Alyvion — настройка окружения сборки.
#
#  Использование:
#      source scripts/env.sh
#
#  Скрипт подключает инструменты сборки (.NET SDK и cargo) и кэши пакетов.
#
#  Про кэши. По умолчанию cargo и NuGet складывают пакеты в домашний каталог.
#  На этом стенде домашний каталог смонтирован ТОЛЬКО ДЛЯ ЧТЕНИЯ, поэтому
#  кэши вынесены внутрь каталога проекта. Если таких каталогов нет
#  (обычная машина, в том числе Windows), используются настройки
#  по умолчанию — ничего дополнительно делать не нужно.
# =============================================================================

# Каталог Core (alyvion-core) — в нём лежат решение, скрипты, журналы и база.
ALYVION_CORE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ALYVION_CORE_ROOT

# Каталог всего проекта (alyvion-core + alyvion-agent + alyvion-shared).
ALYVION_PROJECT_ROOT="$(cd "$ALYVION_CORE_ROOT/.." && pwd)"
export ALYVION_PROJECT_ROOT

# --- .NET -------------------------------------------------------------------
export DOTNET_ROOT="${DOTNET_ROOT:-$HOME/.dotnet}"
export PATH="$DOTNET_ROOT:$DOTNET_ROOT/tools:$PATH"

# --- Rust -------------------------------------------------------------------
if [ -d "$ALYVION_PROJECT_ROOT/.toolchain/cargo" ]; then
    export CARGO_HOME="$ALYVION_PROJECT_ROOT/.toolchain/cargo"
fi

# Офлайн-режим cargo. По умолчанию ВЫКЛЮЧЕН, и это осознанно.
#
# Раньше здесь стояло `CARGO_NET_OFFLINE=true` по умолчанию. На стенде с
# готовым кэшем это работало, но на любой другой машине давало нерабочую
# сборку: cargo не мог скачать отсутствующие крейты, а сообщение говорило
# о неудачной загрузке, а не о запрете сети — причину было не видно.
#
# Офлайн-режим не ускоряет сборку: cargo и так берёт уже скачанное из кэша
# и не перекачивает повторно. Включайте его только при сборке без сети:
#     ALYVION_OFFLINE=1 source scripts/env.sh
if [ "${ALYVION_OFFLINE:-0}" = "1" ]; then
    export CARGO_NET_OFFLINE=true
else
    export CARGO_NET_OFFLINE=false
fi

# --- NuGet ------------------------------------------------------------------
if [ -d "$ALYVION_PROJECT_ROOT/.toolchain/nuget" ]; then
    export NUGET_PACKAGES="$ALYVION_PROJECT_ROOT/.toolchain/nuget"
fi

echo "Alyvion build environment"
echo "  ALYVION_CORE_ROOT    = $ALYVION_CORE_ROOT"
echo "  ALYVION_PROJECT_ROOT = $ALYVION_PROJECT_ROOT"
echo "  DOTNET_ROOT          = $DOTNET_ROOT  ($(command -v dotnet >/dev/null && dotnet --version || echo 'НЕ НАЙДЕН'))"
echo "  CARGO_HOME           = ${CARGO_HOME:-<по умолчанию>} ($(command -v cargo >/dev/null && cargo --version || echo 'НЕ НАЙДЕН'))"
echo "  CARGO_NET_OFFLINE    = $CARGO_NET_OFFLINE"
