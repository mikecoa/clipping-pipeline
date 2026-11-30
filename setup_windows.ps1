# One-time setup on Windows. Run from the project folder in PowerShell:
#   powershell -ExecutionPolicy Bypass -File setup_windows.ps1
# Safe to run again: it skips what's already installed.

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User")
}

function Run($exe, [string[]]$argList) {
    & $exe @argList
    if ($LASTEXITCODE -ne 0) { throw "Failed: $exe $($argList -join ' ')" }
}

Write-Host "== 1/5 Tools (Python 3.11, Git, FFmpeg full build, Deno) ==" -ForegroundColor Cyan
$tools = @("Python.Python.3.11", "Git.Git", "Gyan.FFmpeg", "DenoLand.Deno")
foreach ($id in $tools) {
    winget list --id $id -e | Out-Null
    if ($LASTEXITCODE -eq 0) { Write-Host "  $id already installed"; continue }
    winget install --id $id -e --source winget
}
Refresh-Path

Write-Host "== 2/5 Virtual environment ==" -ForegroundColor Cyan
if (-not (Test-Path ".venv\Scripts\python.exe")) { Run "py" @("-3.11", "-m", "venv", ".venv") }
$py = ".venv\Scripts\python.exe"
Run $py @("-m", "pip", "install", "-U", "pip", "wheel")

Write-Host "== 3/5 PyTorch for CUDA 12.8 (RTX 50-series) ==" -ForegroundColor Cyan
Run $py @("-m", "pip", "install", "torch==2.8.0", "torchaudio==2.8.0", "torchvision==0.23.0",
          "--index-url", "https://download.pytorch.org/whl/cu128")

Write-Host "== 4/5 Pipeline packages ==" -ForegroundColor Cyan
Run $py @("-m", "pip", "install", "-r", "requirements-windows.txt")
# python-magic needs a separate libmagic DLL on Windows; python-magic-bin bundles it.
& $py -m pip uninstall -y python-magic python-magic-bin | Out-Null
Run $py @("-m", "pip", "install", "python-magic-bin")

Write-Host "== 5/5 Settings and checks ==" -ForegroundColor Cyan
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "  Created .env - add your tokens to it (see README)." -ForegroundColor Yellow
}
& $py -m pipeline.doctor --gpu
Write-Host ""
Write-Host "Done. Run the pipeline with: .venv\Scripts\python -m pipeline.run <URL> --peaks 3 --skip-publish"
