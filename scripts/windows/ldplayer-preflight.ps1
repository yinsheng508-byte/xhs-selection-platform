param(
    [Parameter(Mandatory = $true)]
    [string]$InstallDir,
    [int]$Index = 0,
    [switch]$Launch,
    [switch]$OpenXhs
)

$ErrorActionPreference = 'Stop'

if ($Index -lt 0) { throw 'Index must be zero or greater.' }
$install = (Resolve-Path -LiteralPath $InstallDir).Path
$console = Join-Path $install 'ldconsole.exe'
if (-not (Test-Path -LiteralPath $console)) {
    $console = Join-Path $install 'dnconsole.exe'
}
$adb = Join-Path $install 'adb.exe'
if (-not (Test-Path -LiteralPath $console) -or -not (Test-Path -LiteralPath $adb)) {
    throw "LDPlayer console or ADB was not found in $install"
}

function Get-Instance {
    $row = @(& $console list2 | Where-Object { $_ -match "^$Index," })
    if ($row.Count -ne 1) { throw "Expected one LDPlayer instance with index $Index; found $($row.Count)." }
    $parts = $row[0] -split ','
    if ($parts.Count -lt 7) { throw 'Unexpected ldconsole list2 format.' }
    return [pscustomobject]@{
        Index = [int]$parts[0]
        Running = [int]$parts[4] -ne 0
        VmPid = [int]$parts[6]
    }
}

$instance = Get-Instance
if (-not $instance.Running -and $Launch) {
    & $console launch --index $Index | Out-Null
    $deadline = (Get-Date).AddSeconds(90)
    do {
        Start-Sleep -Seconds 2
        $instance = Get-Instance
    } until (($instance.Running -and $instance.VmPid -gt 0) -or (Get-Date) -ge $deadline)
}
if (-not $instance.Running -or $instance.VmPid -le 0) {
    throw "LDPlayer instance $Index is not running. Retry with -Launch."
}

# The console's VM PID must own the observed ADB listener. Do not guess a port
# or disturb a shared ADB server when other Android devices may be connected.
$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop |
    Where-Object { $_.OwningProcess -eq $instance.VmPid -and $_.LocalPort -ge 5555 -and $_.LocalPort -le 65535 } |
    Sort-Object LocalPort -Unique)
if ($listeners.Count -ne 1) {
    throw "Expected one ADB listener owned by VM PID $($instance.VmPid); found $($listeners.Count). Check LDPlayer ADB settings."
}
$port = [int]$listeners[0].LocalPort
$serial = "127.0.0.1:$port"
$deadline = (Get-Date).AddSeconds(90)
$ready = $false
do {
    & $adb connect $serial 2>&1 | Out-Null
    $devices = @(& $adb devices -l)
    if ($devices | Where-Object { $_ -match "^$([regex]::Escape($serial))\s+device\b" }) {
        $bootId = ((& $adb -s $serial shell cat /proc/sys/kernel/random/boot_id 2>$null) -join '').Trim()
        $booted = ((& $adb -s $serial shell getprop sys.boot_completed 2>$null) -join '').Trim()
        $android = ((& $adb -s $serial shell getprop ro.build.version.release 2>$null) -join '').Trim()
        $ready = $bootId -match '^[0-9a-f-]{36}$' -and $booted -eq '1' -and $android
    }
    if (-not $ready) { Start-Sleep -Seconds 2 }
} until ($ready -or (Get-Date) -ge $deadline)
if (-not $ready) { throw "Android did not finish booting on $serial within 90 seconds." }
$xhsPath = @(& $adb -s $serial shell pm path com.xingin.xhs)
$xhsInstalled = [bool]($xhsPath | Where-Object { $_ -match '^package:' })
if ($OpenXhs) {
    if (-not $xhsInstalled) { throw 'Xiaohongshu (com.xingin.xhs) is not installed.' }
    & $console runapp --index $Index --packagename com.xingin.xhs | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'LDPlayer could not open Xiaohongshu.' }
    $deadline = (Get-Date).AddSeconds(20)
    do {
        Start-Sleep -Seconds 1
        $activity = @(& $adb -s $serial shell dumpsys activity activities)
        $foreground = [bool]($activity | Where-Object { $_ -match 'mResumedActivity:.*com\.xingin\.xhs/' })
    } until ($foreground -or (Get-Date) -ge $deadline)
    if (-not $foreground) { throw 'Xiaohongshu did not reach the foreground.' }
}

$result = [ordered]@{
    install_dir = $install
    instance_index = $Index
    vm_pid = $instance.VmPid
    adb_path = $adb
    serial = $serial
    boot_id = $bootId
    android_version = $android
    xhs_installed = $xhsInstalled
    xhs_open_requested = [bool]$OpenXhs
    xhs_foreground = [bool]$foreground
    checked_at = (Get-Date).ToString('o')
}
$result | ConvertTo-Json -Depth 3
