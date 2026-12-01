# Worldview AI - one-time setup on Windows.
# Run from the project folder in PowerShell:
#     powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
# Safe to run again: it reuses the existing virtual environment and database.

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

Write-Host "1/5 Checking Python..." -ForegroundColor Cyan
$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) { $python = "py -3.12" } else { $python = "python" }
$version = Invoke-Expression "$python --version" 2>&1
Write-Host "    Found $version"
if ($version -notmatch "Python 3\.(1[1-9])") {
    Write-Host "    Python 3.11 or newer is required. Install Python 3.12 from python.org first." -ForegroundColor Red
    exit 1
}

Write-Host "2/5 Creating virtual environment (.venv)..." -ForegroundColor Cyan
if (-not (Test-Path ".venv")) { Invoke-Expression "$python -m venv .venv" }
$venvPy = ".\.venv\Scripts\python.exe"

Write-Host "3/5 Installing packages (free, open source)..." -ForegroundColor Cyan
& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install -r requirements.txt --quiet

Write-Host "4/5 Preparing settings..." -ForegroundColor Cyan
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "    Created .env from .env.example (nothing to fill in yet)."
}

Write-Host "5/5 Creating database and checking setup..." -ForegroundColor Cyan
& $venvPy -m worldview init-db
& $venvPy -m worldview check
& $venvPy -m pytest -q

Write-Host ""
Write-Host "Setup complete. Next: run the hardware benchmark:" -ForegroundColor Green
Write-Host "    .\.venv\Scripts\python.exe -m worldview benchmark"
Write-Host "and, after installing Ollama and running 'ollama pull qwen2.5:3b':"
Write-Host "    .\.venv\Scripts\python.exe -m worldview benchmark --ollama"
