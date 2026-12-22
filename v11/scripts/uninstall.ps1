param(
    [switch]$PurgeData,
    [switch]$DryRun
)

$ErrorActionPreference = "Continue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$V11Dir = Split-Path -Parent $ScriptDir
$ServiceName = "SuperLoggerV11Svc"
$DesktopTaskName = "SuperLoggerV11Desktop"

Write-Output "Uninstalling Super Logger v11..."
if ($DryRun) {
    Write-Output "DRY_RUN=OK (would remove $ServiceName and $DesktopTaskName, PurgeData=$($PurgeData.IsPresent))"
    exit 0
}

Unregister-ScheduledTask -TaskName $DesktopTaskName -Confirm:$false -ErrorAction SilentlyContinue
$PythonExe = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
$ServiceHostPy = Join-Path $V11Dir "service_host.py"
if ($PythonExe -and (Test-Path $ServiceHostPy)) {
    & $PythonExe $ServiceHostPy stop 2>$null
    & $PythonExe $ServiceHostPy remove 2>$null
}

if ($PurgeData) {
    $DataDir = Join-Path $V11Dir "data"
    if (Test-Path $DataDir) {
        Remove-Item -Recurse -Force $DataDir
    }
}
Write-Output "Super Logger v11 uninstall complete."
