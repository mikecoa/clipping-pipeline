# Starts everything for clipping and publishing on Windows, in order:
#   1. Docker Desktop (first clearing the leftover socket files that make it crash on start)
#   2. self-hosted Postiz (docker compose in POSTIZ_DIR, default %USERPROFILE%\postiz)
#   3. the Clipping app, which opens in your browser
# Run it through "Start Clipping Studio.bat". Closing this window stops the Clipping app;
# Docker and Postiz keep running until you quit Docker Desktop.

$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$postizDir = if ($env:POSTIZ_DIR) { $env:POSTIZ_DIR } else { Join-Path $env:USERPROFILE 'postiz' }
$dockerDesktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
$docker = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
$postizUrl = 'http://localhost:4007'

function Say($text, $color = 'Cyan') { Write-Host "==> $text" -ForegroundColor $color }

function Test-Engine {
    & $docker info --format '{{.ServerVersion}}' *> $null
    return $LASTEXITCODE -eq 0
}

function Test-Url($url) {
    try { Invoke-WebRequest -UseBasicParsing $url -TimeoutSec 5 | Out-Null; return $true } catch { return $false }
}

function Test-CurrentClippingApp {
    $config = Invoke-RestMethod 'http://127.0.0.1:8765/api/config' -TimeoutSec 5
    return $config.server_version -eq (Get-FileHash (Join-Path $repo 'pipeline\app.py')).Hash
}

# Docker Desktop on this PC leaves socket files behind that Windows can't open or delete,
# and the next start crashes on them ("rename ... .sock.stale: The file cannot be accessed
# by the system"). With Docker stopped, delete what can be deleted and move the folder
# aside when something is stuck; Docker creates a fresh one.
function Clear-StaleDockerSockets {
    foreach ($dir in @((Join-Path $env:LOCALAPPDATA 'Docker\run'), (Join-Path $env:LOCALAPPDATA 'docker-secrets-engine'))) {
        if (-not (Test-Path $dir)) { continue }
        $stuck = 0
        foreach ($f in @(Get-ChildItem $dir -Force -ErrorAction SilentlyContinue)) {
            try { [IO.File]::Delete($f.FullName) } catch { $stuck++ }
        }
        if ($stuck) {
            $aside = (Split-Path $dir -Leaf) + '.stale-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
            try { Rename-Item $dir $aside -ErrorAction Stop; Say "Moved Docker's leftover files aside ($aside)" 'DarkGray' }
            catch { Say "Couldn't clear $dir ($($_.Exception.Message)); Docker may show an error." 'Yellow' }
        }
    }
}

function Start-PublishingServices {
# --- 1. Docker ---------------------------------------------------------------
if (-not (Test-Path $docker)) {
    Say 'Docker Desktop is not installed, so Postiz (publishing) is skipped.' 'Yellow'
} elseif (Test-Engine) {
    Say 'Docker is running.' 'Green'
} else {
    if (-not (Get-Process 'Docker Desktop' -ErrorAction SilentlyContinue)) {
        Clear-StaleDockerSockets
        Say 'Starting Docker Desktop...'
        Start-Process $dockerDesktop
    } else {
        Say 'Docker Desktop is starting...'
    }
    $deadline = (Get-Date).AddMinutes(4)
    while (-not (Test-Engine) -and (Get-Date) -lt $deadline) { Start-Sleep 3 }
    if (Test-Engine) { Say 'Docker is running.' 'Green' }
    else { Say "Docker didn't start within 4 minutes. Check the Docker Desktop window for an error. Continuing without Postiz." 'Yellow' }
}

# --- 2. Postiz ---------------------------------------------------------------
if ((Test-Path $docker) -and (Test-Engine)) {
    if (Test-Path (Join-Path $postizDir 'docker-compose.yaml')) {
        Say 'Starting Postiz...'
        Push-Location $postizDir
        & $docker compose up -d 2>&1 | Out-Null
        Pop-Location
        $deadline = (Get-Date).AddMinutes(3)
        while (-not (Test-Url $postizUrl) -and (Get-Date) -lt $deadline) { Start-Sleep 3 }
        if (Test-Url $postizUrl) { Say "Postiz is running at $postizUrl" 'Green' }
        else { Say "Postiz didn't answer at $postizUrl yet; it may need another minute." 'Yellow' }
    } else {
        Say "No Postiz found in $postizDir, so publishing is skipped (set POSTIZ_DIR if it's elsewhere)." 'Yellow'
    }
}

# --- 2b. Cloudflare Tunnel (public HTTPS address for Postiz, needed by TikTok) -
# Runs only if a tunnel is configured in %USERPROFILE%\.cloudflared\config.yml.
$tunnelConfig = Join-Path $env:USERPROFILE '.cloudflared\config.yml'
$cloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (-not $cloudflared) {
    $cloudflared = @("${env:ProgramFiles(x86)}\cloudflared\cloudflared.exe", "$env:ProgramFiles\cloudflared\cloudflared.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
}
if ((Test-Path $tunnelConfig) -and $cloudflared) {
    $publicHost = (Select-String -Path $tunnelConfig -Pattern '^\s*-?\s*hostname:\s*(\S+)' |
        Select-Object -First 1).Matches.Groups[1].Value
    if (Get-Process cloudflared -ErrorAction SilentlyContinue) {
        Say "The tunnel is running: https://$publicHost" 'Green'
    } else {
        Say 'Starting the Cloudflare tunnel...'
        Start-Process $cloudflared -ArgumentList 'tunnel', 'run' -WindowStyle Hidden
        Start-Sleep 5
        if (Get-Process cloudflared -ErrorAction SilentlyContinue) { Say "Postiz is online at https://$publicHost" 'Green' }
        else { Say "The tunnel didn't start; run: cloudflared tunnel run" 'Yellow' }
    }
}

}

# The Telegram workflow only needs the local clipping app. Start the old Postiz
# stack only when explicitly requested.
if ($env:START_POSTIZ -eq '1') { Start-PublishingServices }
else { Say 'Starting Clipping Studio.' }

# --- 3. Clipping app ---------------------------------------------------------
if (Test-Url 'http://127.0.0.1:8765/api/config') {
    if (Test-CurrentClippingApp) {
        Say 'The Clipping app is already running; opening it.' 'Green'
        Start-Process 'http://127.0.0.1:8765'
        Start-Sleep 3
        exit 0
    }
    $active = Invoke-RestMethod 'http://127.0.0.1:8765/api/status' -TimeoutSec 5 -ErrorAction Stop
    if ($active.state -eq 'running') {
        Say 'An older Clipping app is finishing a job. Run this launcher again after it finishes.' 'Yellow'
        exit 1
    }
    Say 'An older Clipping app is still using port 8765; restarting it with the current code.' 'Yellow'
    $servedPage = (Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:8765/' -TimeoutSec 5).Content
    $currentPage = Get-Content (Join-Path $repo 'pipeline\app.html') -Raw -Encoding UTF8
    $sameProjectPage = $servedPage -eq $currentPage
    $listeners = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
    foreach ($processId in @($listeners | Select-Object -ExpandProperty OwningProcess -Unique)) {
        $listenerProcess = Get-Process -Id $processId -ErrorAction SilentlyContinue
        $pythonPath = if ($listenerProcess) { $listenerProcess.Path } else { $null }
        $expectedPython = Join-Path $repo '.venv\Scripts\python.exe'
        $processInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction SilentlyContinue
        $commandLine = if ($processInfo) { [string]$processInfo.CommandLine } else { '' }
        $isPython = $listenerProcess -and $listenerProcess.ProcessName -like 'python*'
        $isAppCommand = $commandLine -match '(?:^|\s)-m\s+pipeline\.app(?:\s|$)' -or
                        $commandLine.Contains('import pipeline.app')
        $isExpectedPython = $pythonPath -and [IO.Path]::GetFullPath($pythonPath) -ieq [IO.Path]::GetFullPath($expectedPython)
        $mentionsThisRepo = $commandLine.IndexOf($repo, [StringComparison]::OrdinalIgnoreCase) -ge 0
        if ($isPython -and $isAppCommand -and ($isExpectedPython -or $mentionsThisRepo -or $sameProjectPage)) {
            Stop-Process -Id $processId -Force
        } else {
            Say "Port 8765 is held by a process that doesn't identify as this repository's app (PID $processId); it was left alone." 'Red'
            exit 1
        }
    }
    Start-Sleep 2
}
Say 'Starting the Clipping app (it opens in your browser). Keep this window open while you use it.'
Set-Location $repo
& (Join-Path $repo '.venv\Scripts\python.exe') -m pipeline.app
exit $LASTEXITCODE
