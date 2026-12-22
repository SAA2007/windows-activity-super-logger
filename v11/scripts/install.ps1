param(
    [switch]$Unattended,
    [ValidateSet("owner_hub", "managed_agent", "standalone")]
    [string]$Role = "owner_hub",
    [string]$JoinToken = "",
    [string]$NodeName = $env:COMPUTERNAME,
    [string]$BaseFolder = "",
    [switch]$UnattendedHomePc,
    [switch]$SetupCloudflared,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$V11Dir = Split-Path -Parent $ScriptDir
$ServiceName = "SuperLoggerV11Svc"
$DesktopTaskName = "SuperLoggerV11Desktop"

$HubUrl = ""
$EnrollTok = ""
$OwnerPub = ""

if ($JoinToken -ne "") {
    if (-not $JoinToken.StartsWith("sl11-join://")) {
        Write-Error "Invalid JoinToken prefix (expected sl11-join://)"
        exit 1
    }
    $RawB64 = $JoinToken.Substring("sl11-join://".Length).Replace("-", "+").Replace("_", "/")
    switch ($RawB64.Length % 4) {
        2 { $RawB64 += "==" }
        3 { $RawB64 += "=" }
    }
    $JsonText = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($RawB64))
    $Parsed = $JsonText | ConvertFrom-Json
    $HubUrl = [string]$Parsed.hub
    $EnrollTok = [string]$Parsed.tok
    $OwnerPub = [string]$Parsed.pub
    if (-not $HubUrl -or -not $EnrollTok -or -not $OwnerPub) {
        Write-Error "JoinToken missing required fields (hub/tok/pub)."
        exit 1
    }
}

Write-Output "=== Super Logger v11 Unattended Installer ==="
Write-Output "ROLE=$Role"
Write-Output "NODE_NAME=$NodeName"
Write-Output "V11_DIR=$V11Dir"
Write-Output "SERVICE_NAME=$ServiceName"
Write-Output "TASK_NAME=$DesktopTaskName"
Write-Output "HUB_URL=$HubUrl"
Write-Output "UNATTENDED_POWERCFG=$($UnattendedHomePc.IsPresent)"
Write-Output "CLOUDFLARED_HTTP2=$($SetupCloudflared.IsPresent)"

if ($DryRun) {
    Write-Output "DRY_RUN=OK (no system changes made)"
    exit 0
}

# 1. Locate Python or bootstrap isolated env via uv
$PythonExe = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
if (-not $PythonExe) {
    Write-Output "Python not found; installing uv to bootstrap Python..."
    if (Get-Command winget.exe -ErrorAction SilentlyContinue) {
        winget install --id astral-sh.uv -e --silent --accept-package-agreements --accept-source-agreements
    }
    $PythonExe = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
}
if (-not $PythonExe) {
    Write-Error "Python 3.11+ could not be located."
    exit 1
}
$PythonW = Join-Path (Split-Path -Parent $PythonExe) "pythonw.exe"
if (-not (Test-Path $PythonW)) { $PythonW = $PythonExe }

# 2. Install dependencies
Write-Output "Installing v11 Python dependencies..."
& $PythonExe -m pip install -r (Join-Path $V11Dir "requirements.txt") --disable-pip-version-check --no-input | Out-Null

# 3. Write/update config.json safely
$ConfigPath = Join-Path $V11Dir "config.json"
$DataPath = if ($BaseFolder -ne "") { $BaseFolder } else { Join-Path $V11Dir "data" }
$CfgObj = if (Test-Path $ConfigPath) { Get-Content $ConfigPath -Raw | ConvertFrom-Json } else { Get-Content (Join-Path $V11Dir "config.example.json") -Raw | ConvertFrom-Json }
$CfgObj.node.role = $Role
$CfgObj.node.node_name = $NodeName
$CfgObj.node.base_folder = $DataPath
$CfgObj.node.expose_local_ui = ($Role -ne "managed_agent")
if ($HubUrl -ne "") {
    $CfgObj.network.hub_wss_urls = @($HubUrl)
    $CfgObj.auth.enrollment_token = $EnrollTok
    $CfgObj.auth.owner_public_key_b64 = $OwnerPub
}
if ($SetupCloudflared) {
    $CfgObj.network.cloudflared_enabled = $true
    $CfgObj.network.cloudflared_protocol = "http2"
}
$CfgObj | ConvertTo-Json -Depth 8 | Set-Content -Path $ConfigPath -Encoding UTF8

# 4. Unattended KSA Home PC power policy tweaks (never sleep on AC, monitor off in 15m)
if ($UnattendedHomePc) {
    Write-Output "Applying unattended AC power policy (no sleep, monitor off 15m)..."
    powercfg /change standby-timeout-ac 0
    powercfg /change hibernate-timeout-ac 0
    powercfg /change monitor-timeout-ac 15
}

# 5. Optional Cloudflare Tunnel (HTTP/2 over TCP 443 — zero UDP/QUIC)
if ($SetupCloudflared -and -not (Get-Command cloudflared.exe -ErrorAction SilentlyContinue)) {
    if (Get-Command winget.exe -ErrorAction SilentlyContinue) {
        Write-Output "Installing cloudflared via winget..."
        winget install --id Cloudflare.cloudflared -e --silent --accept-package-agreements --accept-source-agreements
    }
}

# 6. Register Permanent Layer 1 Windows Service (LocalSystem, auto-start at boot)
$ServiceHostPy = Join-Path $V11Dir "service_host.py"
try {
    & $PythonExe $ServiceHostPy --startup auto install | Out-Null
    & $PythonExe $ServiceHostPy start | Out-Null
    Write-Output "Installed & started Windows Service: $ServiceName"
} catch {
    Write-Warning "Service registration skipped (run as Administrator for SYSTEM service): $_"
}

# 7. Register Permanent Layer 2 Interactive Session Task (pythonw, zero console, battery-safe)
$MainPy = Join-Path $V11Dir "main.py"
$Action = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$MainPy`"" -WorkingDirectory $V11Dir
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName $DesktopTaskName -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Force | Out-Null
Write-Output "Registered Interactive Task: $DesktopTaskName"

if ($Unattended) {
    Start-ScheduledTask -TaskName $DesktopTaskName -ErrorAction SilentlyContinue
}
Write-Output "Super Logger v11 installation complete."
