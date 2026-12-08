<#
Windows 服务启动/停止（后台运行，关闭窗口不影响）。Mac 请改用 ./scripts/mac/dev。
用法（在仓库根目录的 PowerShell 中）：
  powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 start                 # 启动 API + Web
  powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 start -WithWorker     # 另启动 Web 监控 Worker
  powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 start -CollectorConfig data\collector.json
                                                                                          # 另启动手机采集执行器
  powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 status
  powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 stop
日志：data\logs\<组件>.log；进程号：data\run\<组件>.pid
#>
param(
    [Parameter(Position = 0)][ValidateSet('start', 'stop', 'status', 'restart')][string]$Action = 'status',
    [switch]$WithWorker,
    [string]$CollectorConfig
)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $Root
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$RunDir = Join-Path $Root 'data\run'
$LogDir = Join-Path $Root 'data\logs'
$Venv = Join-Path $Root '.venv\Scripts'

function Read-EnvValue([string]$Name, [string]$Default) {
    if (Test-Path .env) {
        foreach ($line in Get-Content .env -Encoding UTF8) {
            if ($line -match "^\s*$Name\s*=\s*(.+?)\s*$") { return $Matches[1].Trim('"').Trim("'") }
        }
    }
    return $Default
}
$ApiPort = Read-EnvValue 'XHS_API_PORT' '18000'
$WebPort = Read-EnvValue 'XHS_WEB_PORT' '15173'

function Get-Spec([string]$Name) {
    switch ($Name) {
        'api' { return @{ Exe = Join-Path $Venv 'xhs-api.exe'; Args = @(); Cwd = $Root } }
        'web' {
            $node = (Get-Command node -ErrorAction SilentlyContinue).Source
            if (-not $node) { throw '未找到 node，请先安装 Node.js 并重新打开 PowerShell' }
            $vite = Join-Path $Root 'apps\web\node_modules\vite\bin\vite.js'
            if (-not (Test-Path $vite)) { throw '前端依赖未安装，请先运行 scripts\windows\setup.ps1' }
            return @{ Exe = $node; Args = @("`"$vite`"", '--host', '127.0.0.1', '--port', $WebPort, '--strictPort'); Cwd = Join-Path $Root 'apps\web' }
        }
        'worker' { return @{ Exe = Join-Path $Venv 'xhs-monitor-worker.exe'; Args = @(); Cwd = $Root } }
        'collector' {
            $cfg = (Resolve-Path $CollectorConfig).Path
            # 单设备 / 双设备配置都由 multidevice 运行时处理
            return @{ Exe = Join-Path $Venv 'python.exe'; Args = @('-m', 'xhs_platform.mobile.multidevice.runtime', '--config', "`"$cfg`""); Cwd = $Root }
        }
    }
}

function Get-RunningProcess([string]$Name) {
    $pidFile = Join-Path $RunDir "$Name.pid"
    if (-not (Test-Path $pidFile)) { return $null }
    $procId = [int](Get-Content $pidFile -Raw)
    $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if (-not $proc) { Remove-Item $pidFile -Force; return $null }
    return $proc
}

function Start-Component([string]$Name) {
    if (Get-RunningProcess $Name) { Write-Host "[$Name] 已在运行，跳过"; return }
    $spec = Get-Spec $Name
    if (-not (Test-Path $spec.Exe)) { throw "[$Name] 未找到 $($spec.Exe)，请先运行 scripts\windows\setup.ps1" }
    New-Item -ItemType Directory -Force -Path $RunDir, $LogDir | Out-Null
    $log = Join-Path $LogDir "$Name.log"
    $err = Join-Path $LogDir "$Name.err.log"
    $startArgs = @{
        FilePath = $spec.Exe; WorkingDirectory = $spec.Cwd; WindowStyle = 'Hidden'; PassThru = $true
        RedirectStandardOutput = $log; RedirectStandardError = $err
    }
    if ($spec.Args.Count -gt 0) { $startArgs.ArgumentList = $spec.Args }
    $proc = Start-Process @startArgs
    Set-Content -Path (Join-Path $RunDir "$Name.pid") -Value $proc.Id -Encoding ASCII
    Write-Host "[$Name] 已启动（PID $($proc.Id)），日志 $log"
}

function Stop-Component([string]$Name) {
    $proc = Get-RunningProcess $Name
    if (-not $proc) { Write-Host "[$Name] 未运行"; return }
    # /T 连同子进程一起结束，只作用于本脚本记录的进程号
    & taskkill.exe /PID $proc.Id /T /F | Out-Null
    Remove-Item (Join-Path $RunDir "$Name.pid") -Force -ErrorAction SilentlyContinue
    Write-Host "[$Name] 已停止"
}

function Show-Status {
    foreach ($name in 'api', 'web', 'worker', 'collector') {
        $proc = Get-RunningProcess $name
        if ($proc) { Write-Host ("[{0}] 运行中 PID {1}" -f $name, $proc.Id) } else { Write-Host "[$name] 未运行" }
    }
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$ApiPort/api/v1/health" -TimeoutSec 5
        Write-Host "API 健康检查：$($health | ConvertTo-Json -Compress -Depth 4)"
    } catch {
        Write-Host "API 健康检查失败（http://127.0.0.1:$ApiPort）：$($_.Exception.Message)" -ForegroundColor Yellow
    }
    Write-Host "Web 页面：http://127.0.0.1:$WebPort/"
}

$components = @('api', 'web')
if ($WithWorker) { $components += 'worker' }
if ($CollectorConfig) { $components += 'collector' }

switch ($Action) {
    'start' { $components | ForEach-Object { Start-Component $_ }; Start-Sleep -Seconds 3; Show-Status }
    'stop' { 'collector', 'worker', 'web', 'api' | ForEach-Object { Stop-Component $_ } }
    'restart' {
        'collector', 'worker', 'web', 'api' | ForEach-Object { Stop-Component $_ }
        $components | ForEach-Object { Start-Component $_ }; Start-Sleep -Seconds 3; Show-Status
    }
    'status' { Show-Status }
}
