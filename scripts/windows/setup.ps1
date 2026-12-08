<#
Windows 一键安装：按锁文件安装 Python / 前端依赖，生成本机 .env，并做环境自检。
用法（在仓库根目录的 PowerShell 中）：
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
  ... -WithCapture   另装手机采集用的独立抓包环境（雷电）
  ... -WithBrowser   另装 Web 监控用的 Chromium
  ... -NoWeb         不装前端（只用手机采集 / 千帆）
本脚本不会安装或修改系统软件、数据库和模拟器；缺什么会提示你自己装。
#>
param(
    [switch]$NoWeb,
    [switch]$WithCapture,
    [switch]$WithBrowser
)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $Root
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Say([string]$Text) { Write-Host "`n==> $Text" -ForegroundColor Cyan }
function Run([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "命令失败：$Exe $($Arguments -join ' ')" }
}

Say '检查必备工具'
$missing = @()
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { $missing += 'git   -> winget install --id Git.Git --exact' }
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { $missing += 'uv    -> winget install --id astral-sh.uv --exact' }
if (-not $NoWeb) {
    if (-not (Get-Command node -ErrorAction SilentlyContinue)) { $missing += 'node  -> winget install --id OpenJS.NodeJS.LTS --exact' }
    if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) { $missing += 'pnpm  -> npm install --global pnpm@11.2.2' }
}
if ($missing.Count -gt 0) {
    Write-Host '缺少以下工具，请先安装，然后【重新打开 PowerShell】再运行本脚本：' -ForegroundColor Yellow
    $missing | ForEach-Object { Write-Host "  - $_" }
    exit 1
}
Write-Host '必备工具已就绪'

Say '安装 Python 3.12 与项目依赖（uv.lock）'
Run uv @('python', 'install', '3.12')
Run uv @('sync', '--locked', '--group', 'mobile', '--group', 'browser', '--group', 'datasets')

if (-not $NoWeb) {
    Say '安装并构建 Web 前端（pnpm-lock.yaml）'
    Run pnpm @('install', '--frozen-lockfile')
    Run pnpm @('--dir', 'apps/web', 'build')
}

if ($WithBrowser) {
    Say '安装 Web 监控使用的 Chromium'
    Run uv @('run', 'playwright', 'install', 'chromium')
}

if ($WithCapture) {
    Say '创建手机采集抓包环境 data\capture-runtime'
    $capPy = Join-Path $Root 'data\capture-runtime\Scripts\python.exe'
    if (-not (Test-Path $capPy)) { Run uv @('venv', '--python', '3.12', 'data\capture-runtime') }
    Run uv @('pip', 'install', '--python', $capPy, '-r', 'src\xhs_platform\mobile\capture\runtime-requirements-windows.lock')
    Run uv @('pip', 'install', '--python', $capPy, '--no-deps', '-e', '.')
}

Say '准备本机配置 .env'
if (Test-Path .env) {
    Write-Host '.env 已存在，保持不变'
} else {
    (Get-Content .env.example -Encoding UTF8) -replace '^XHS_MONITOR_UA_PLATFORM=.*$', 'XHS_MONITOR_UA_PLATFORM=Windows' |
        Set-Content .env -Encoding UTF8
    Write-Host '已从 .env.example 生成 .env —— 请把其中的 REPLACE_ME 改成你自己的数据库密码'
}

Say '环境自检'
& uv run python scripts/doctor.py

Write-Host @'

安装步骤完成。接下来：
  1. 按 docs\installation\windows.md 建好自己的 PostgreSQL 数据库并修改 .env
  2. 初始化数据库：uv run alembic upgrade head
  3. 启动服务：powershell -ExecutionPolicy Bypass -File scripts\windows\dev.ps1 start
'@
