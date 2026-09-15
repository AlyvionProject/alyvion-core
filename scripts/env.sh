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

# Каталог всего проекта (alyvion-core + alyvion-agent + proto).
ALYVION_PROJECT_ROOT="$(cd "$ALYVION_CORE_ROOT/.." && pwd)"
export ALYVION_PROJECT_ROOT

# --- .NET -------------------------------------------------------------------
export DOTNET_ROOT="${DOTNET_ROOT:-$HOME/.dotnet}"
export PATH="$DOTNET_ROOT:$DOTNET_ROOT/tools:$PATH"

# --- Rust -------------------------------------------------------------------
if [ -d "$ALYVION_PROJECT_ROOT/.toolchain/cargo" ]; then
    export CARGO_HOME="$ALYVION_PROJECT_ROOT/.toolchain/cargo"
fi

# Сборка Rust-агента офлайн: в кэше уже лежат нужные крейты,
# а сеть до crates.io в этой среде нестабильна.
export CARGO_NET_OFFLINE="${CARGO_NET_OFFLINE:-true}"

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
