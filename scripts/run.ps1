<#
=============================================================================
  Alyvion Core — запуск одной командой (Windows, PowerShell).

  Запускать из каталога alyvion-core:
      .\scripts\run.ps1

  Если PowerShell запрещает запуск скриптов, выполните один раз:
      Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

  Core — ОДИН процесс: сервер приёма данных (порт 5050) и панель оператора
  (порт 5080) делят один реестр подключений. В прежней версии на .NET это
  были два процесса, связанные через общую базу, из-за чего панель не
  видела живых соединений и команды приходилось отправлять фоновой службой.

  Использование:
      .\scripts\run.ps1                 # Core на SQLite
      .\scripts\run.ps1 -WithAgent      # Core + локальный агент
      .\scripts\run.ps1 -Postgres       # Core на PostgreSQL
      .\scripts\run.ps1 -Install        # установить зависимости и запустить
      .\scripts\run.ps1 -AgentOnly      # только агент (Core уже запущен)

  Требуется Python 3.11 или новее: https://www.python.org/downloads/
  При установке отметьте «Add Python to PATH».
=============================================================================
#>

[CmdletBinding()]
param(
    [switch]$WithAgent,
    [switch]$AgentOnly,
    [switch]$Postgres,
    [switch]$Install
)

$ErrorActionPreference = "Stop"

$CoreRoot    = Split-Path -Parent $PSScriptRoot
$ProjectRoot = Split-Path -Parent $CoreRoot

$GrpcPort = if ($env:ALYVION_GRPC_PORT) { $env:ALYVION_GRPC_PORT } else { "5050" }
$WebPort  = if ($env:ALYVION_WEB_PORT)  { $env:ALYVION_WEB_PORT }  else { "5080" }

$env:ALYVION_GRPC_PORT = $GrpcPort
$env:ALYVION_WEB_PORT  = $WebPort

if ($Postgres) {
    $env:ALYVION_DB_BACKEND = "postgres"
} elseif (-not $env:ALYVION_DB_BACKEND) {
    $env:ALYVION_DB_BACKEND = "sqlite"
}

# --- Поиск Python -----------------------------------------------------------
function Find-Python {
    # py -3 — штатный запускатель Windows: он сам находит установленный
    # Python и не зависит от того, попал ли он в PATH.
    foreach ($candidate in @("py", "python", "python3")) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($cmd) {
            try {
                $version = & $candidate --version 2>&1
                if ($LASTEXITCODE -eq 0) {
                    return @{ Exe = $candidate; Version = "$version" }
                }
            } catch {
                continue
            }
        }
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    Write-Host "Python не найден." -ForegroundColor Red
    Write-Host ""
    Write-Host "Установите Python 3.11 или новее:"
    Write-Host "    https://www.python.org/downloads/"
    Write-Host ""
    Write-Host "При установке обязательно отметьте «Add Python to PATH»."
    exit 1
}

Write-Host "Python: $($python.Version) ($($python.Exe))"

# --- Виртуальное окружение --------------------------------------------------
$VenvDir    = Join-Path $CoreRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Виртуальное окружение не найдено, создаю…"
    & $python.Exe -m venv $VenvDir
    if (-not (Test-Path $VenvPython)) {
        Write-Host "Не удалось создать виртуальное окружение в $VenvDir" -ForegroundColor Red
        exit 1
    }
    # Окружение создано только что — зависимости в нём точно не стоят.
    $Install = $true
}

if ($Install) {
    Write-Host "Установка зависимостей…"
    & $VenvPython -m pip install --quiet --upgrade pip
    & $VenvPython -m pip install --quiet -r (Join-Path $CoreRoot "requirements.txt")
    if ($env:ALYVION_DB_BACKEND -eq "postgres") {
        & $VenvPython -m pip install --quiet -r (Join-Path $CoreRoot "requirements-postgres.txt")
    }
    Write-Host "Зависимости установлены."
}

# --- Агент ------------------------------------------------------------------
$AgentCandidates = @(
    (Join-Path $ProjectRoot "alyvion-agent\target\release\alyvion-agent.exe"),
    (Join-Path $ProjectRoot "alyvion-agent\target\debug\alyvion-agent.exe"),
    (Join-Path $ProjectRoot "alyvion-agent\dist\alyvion-agent.exe")
)
$AgentBin = $AgentCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

Write-Host "=============================================================================="
Write-Host " Alyvion Core"
Write-Host "   хранилище      : $($env:ALYVION_DB_BACKEND)"
Write-Host "   приём данных   : http://0.0.0.0:$GrpcPort  (gRPC, HTTP/2)"
Write-Host "   панель         : http://localhost:$WebPort"
Write-Host "=============================================================================="

# --- Только агент -----------------------------------------------------------
if ($AgentOnly) {
    if (-not $AgentBin) {
        Write-Host "Агент не собран." -ForegroundColor Red
        Write-Host "Соберите его:  cd alyvion-agent; .\build.ps1"
        exit 1
    }
    Write-Host "Запуск агента: $AgentBin"
    $env:ALYVION_CORE_URL = "http://127.0.0.1:$GrpcPort"
    & $AgentBin
    exit $LASTEXITCODE
}

# --- Проверка занятости портов ---------------------------------------------
function Test-PortBusy([int]$Port) {
    # Get-NetTCPConnection есть не везде (старые редакции Windows),
    # поэтому при его отсутствии проверка просто пропускается.
    $conn = Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue
    if (-not $conn) { return $false }

    try {
        $busy = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction Stop
        return [bool]$busy
    } catch {
        return $false
    }
}

if (Test-PortBusy $GrpcPort) {
    Write-Host "Порт $GrpcPort занят (нужен для приёма данных)." -ForegroundColor Red
    Write-Host "  Другой порт: `$env:ALYVION_GRPC_PORT=6050; .\scripts\run.ps1"
    exit 1
}
if (Test-PortBusy $WebPort) {
    Write-Host "Порт $WebPort занят (нужен для панели)." -ForegroundColor Red
    Write-Host "  Другой порт: `$env:ALYVION_WEB_PORT=6080; .\scripts\run.ps1"
    exit 1
}

# --- Запуск -----------------------------------------------------------------
$AgentProcess = $null

if ($WithAgent) {
    if (-not $AgentBin) {
        Write-Host "Агент не собран." -ForegroundColor Red
        Write-Host "Соберите его:  cd alyvion-agent; .\build.ps1"
        exit 1
    }
    Write-Host "Запуск локального агента…"
    $env:ALYVION_CORE_URL = "http://127.0.0.1:$GrpcPort"
    $AgentProcess = Start-Process -FilePath $AgentBin -PassThru -NoNewWindow
}

try {
    Push-Location $CoreRoot
    & $VenvPython -m alyvion
} finally {
    Pop-Location
    if ($AgentProcess -and -not $AgentProcess.HasExited) {
        Write-Host ""
        Write-Host "Остановка агента…"
        Stop-Process -Id $AgentProcess.Id -ErrorAction SilentlyContinue
    }
}
