<#
=============================================================================
  Alyvion — запуск Core одной командой (Windows, PowerShell).

  Запускать из каталога alyvion-core:
      .\scripts\run.ps1

  Если PowerShell запрещает запуск скриптов, выполните один раз:
      Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

  Core состоит из ДВУХ процессов:
      1. Alyvion.Core.EventCollector — сервер приёма данных (порт 5050).
      2. Alyvion.Core.WebConsole    — консоль оператора (порт 5080).

  Оба процесса используют одну базу (alyvion-core\data\alyvion.db).

  Использование:
      .\scripts\run.ps1                 # Core: приём + консоль
      .\scripts\run.ps1 -WithAgent      # Core + локальный агент
      .\scripts\run.ps1 -NoBuild        # без пересборки (быстрее)
      .\scripts\run.ps1 -GrpcPort 5051 -WebPort 5081

  Остановка — Ctrl+C: оба процесса завершаются согласованно.
=============================================================================
#>

[CmdletBinding()]
param(
    [switch]$WithAgent,
    [switch]$NoBuild,
    [int]$GrpcPort = 5050,
    [int]$WebPort  = 5080
)

$ErrorActionPreference = 'Stop'

# Каталог Core: скрипт лежит в alyvion-core\scripts, поднимаемся на уровень выше.
$CoreRoot    = Split-Path -Parent $PSScriptRoot
$ProjectRoot = Split-Path -Parent $CoreRoot

$LogDir  = Join-Path $CoreRoot 'logs'
$DataDir = Join-Path $CoreRoot 'data'

New-Item -ItemType Directory -Force -Path $LogDir, $DataDir | Out-Null

# --- Вспомогательные функции ------------------------------------------------

function Test-PortBusy {
    param([int]$Port)
    # Проверяем, слушает ли кто-нибудь порт: если да, повторный запуск
    # не сможет занять его, и лучше сообщить об этом сразу.
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $client.Connect('127.0.0.1', $Port)
        $client.Close()
        return $true
    } catch {
        return $false
    }
}

function Assert-PortFree {
    param([int]$Port, [string]$VarName)
    if (Test-PortBusy -Port $Port) {
        Write-Host "ОШИБКА: порт $Port уже занят." -ForegroundColor Red
        Write-Host "  Другой порт:  .\scripts\run.ps1 -$VarName $($Port + 1)"
        Write-Host "  Или остановите прежний запуск (Ctrl+C в его окне)."
        exit 1
    }
}

# Храним запущенные процессы, чтобы гарантированно остановить их в finally.
$script:Children = @()

function Stop-All {
    foreach ($p in $script:Children) {
        if ($p -and -not $p.HasExited) {
            # Сначала вежливо: приложение успевает закрыть соединения
            # и корректно освободить базу данных.
            try { $p.Kill() } catch { }
        }
    }
    foreach ($p in $script:Children) {
        if ($p) {
            try { $p.WaitForExit(4000) | Out-Null } catch { }
        }
    }
    Write-Host ''
    Write-Host 'Alyvion остановлен.'
}

try {
    Write-Host '=============================================================='
    Write-Host '  Alyvion — распределённая система защиты информации'
    Write-Host '=============================================================='
    Write-Host "  Приём данных (gRPC) : http://0.0.0.0:$GrpcPort"
    Write-Host "  Консоль оператора   : http://localhost:$WebPort"
    Write-Host "  Журналы             : $LogDir"
    Write-Host "  База данных         : $DataDir\alyvion.db"
    Write-Host '=============================================================='
    Write-Host ''

    Assert-PortFree -Port $GrpcPort -VarName 'GrpcPort'
    Assert-PortFree -Port $WebPort  -VarName 'WebPort'

    # --- Сборка -------------------------------------------------------------
    if (-not $NoBuild) {
        Write-Host 'Сборка Core (.NET)...'
        $sln = Join-Path $CoreRoot 'AlyvionCore.sln'
        & dotnet build $sln -v q --nologo
        if ($LASTEXITCODE -ne 0) { throw 'Сборка Core завершилась с ошибкой.' }
        Write-Host 'Сборка завершена.'
    }

    $CollectorDll = Join-Path $CoreRoot 'Alyvion.Core.EventCollector\bin\Debug\net10.0\Alyvion.Core.EventCollector.dll'
    $ConsoleDll   = Join-Path $CoreRoot 'Alyvion.Core.WebConsole\bin\Debug\net10.0\Alyvion.Core.WebConsole.dll'

    foreach ($dll in @($CollectorDll, $ConsoleDll)) {
        if (-not (Test-Path $dll)) {
            throw "Не найдена сборка $dll`nЗапустите без -NoBuild, чтобы собрать проект."
        }
    }

    # «Шумные» журналы отключаем: иначе SQL-запросы занимают весь вывод.
    $env:Logging__LogLevel__Microsoft__EntityFrameworkCore__Database__Command = 'Warning'
    $env:Logging__LogLevel__Microsoft__Hosting__Lifetime = 'Warning'
    $env:Logging__LogLevel__Microsoft__AspNetCore = 'Warning'

    # --- 1. Сервер приёма данных --------------------------------------------
    $collectorLog = Join-Path $LogDir 'collector.log'
    $env:ASPNETCORE_URLS  = "http://0.0.0.0:$GrpcPort"
    $env:Alyvion__GrpcPort = "$GrpcPort"

    $collector = Start-Process -FilePath 'dotnet' `
        -ArgumentList "`"$CollectorDll`"" `
        -WorkingDirectory (Join-Path $CoreRoot 'Alyvion.Core.EventCollector') `
        -RedirectStandardOutput $collectorLog `
        -RedirectStandardError  (Join-Path $LogDir 'collector.err.log') `
        -NoNewWindow -PassThru
    $script:Children += $collector

    # Пауза: сервер приёма должен применить миграции раньше, чем это
    # попытается сделать консоль, иначе SQLite отдаст блокировку не тому.
    Start-Sleep -Seconds 4

    # --- 2. Консоль оператора -----------------------------------------------
    $consoleLog = Join-Path $LogDir 'console.log'
    $env:ASPNETCORE_URLS = "http://localhost:$WebPort"
    # Development обязателен: иначе стили и скрипт Blazor (_framework)
    # не подключаются, и страница отдаётся без оформления.
    $env:ASPNETCORE_ENVIRONMENT = 'Development'

    $console = Start-Process -FilePath 'dotnet' `
        -ArgumentList "`"$ConsoleDll`"" `
        -WorkingDirectory (Join-Path $CoreRoot 'Alyvion.Core.WebConsole') `
        -RedirectStandardOutput $consoleLog `
        -RedirectStandardError  (Join-Path $LogDir 'console.err.log') `
        -NoNewWindow -PassThru
    $script:Children += $console

    # --- 3. Опционально: локальный агент ------------------------------------
    if ($WithAgent) {
        $AgentExe = Join-Path $ProjectRoot 'alyvion-agent\target\debug\alyvion-agent.exe'
        if (-not (Test-Path $AgentExe)) {
            $AgentExe = Join-Path $ProjectRoot 'alyvion-agent\target\debug\alyvion-agent'
        }

        if (-not (Test-Path $AgentExe)) {
            Write-Host 'Агент не собран. Соберите его:' -ForegroundColor Yellow
            Write-Host "    cd $ProjectRoot\alyvion-agent; cargo build"
            Write-Host 'Агент пропущен — Core продолжает работу.'
        } else {
            $env:ALYVION_CORE_URL = "http://127.0.0.1:$GrpcPort"
            if (-not $env:RUST_LOG) { $env:RUST_LOG = 'info' }

            $agentLog = Join-Path $LogDir 'agent.log'
            $agent = Start-Process -FilePath $AgentExe `
                -WorkingDirectory (Join-Path $ProjectRoot 'alyvion-agent') `
                -RedirectStandardOutput $agentLog `
                -RedirectStandardError  (Join-Path $LogDir 'agent.err.log') `
                -NoNewWindow -PassThru
            $script:Children += $agent
            Write-Host "Агент запущен (журнал: $agentLog)"
        }
    }

    Write-Host ''
    Write-Host 'Система запущена. Для остановки нажмите Ctrl+C.'
    Write-Host "Открыть консоль: http://localhost:$WebPort"
    Write-Host ''

    # Показываем журналы в текущем окне: без этого вывод процессов
    # остаётся только в файлах и за работой системы не проследить.
    $tailFiles = @($collectorLog, $consoleLog)
    if ($WithAgent) { $tailFiles += (Join-Path $LogDir 'agent.log') }

    Get-Content -Path $tailFiles -Wait -Tail 200
}
finally {
    Stop-All
}
