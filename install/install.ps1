# Install pcaid for the current user on Windows.
#
# Run from PowerShell:
#   powershell -ExecutionPolicy Bypass -File install\install.ps1
#
# This does NOT need the internet: the program is pure Python and the launcher
# points at this folder. Ollama and the model are separate downloads.
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$BinDir = Join-Path $env:LOCALAPPDATA "pcaid"

function Fail($Message) {
    Write-Host "Error: $Message" -ForegroundColor Red
    exit 1
}

$Python = Get-Command python -ErrorAction SilentlyContinue
if (-not $Python) { $Python = Get-Command python3 -ErrorAction SilentlyContinue }
if (-not $Python) { Fail "Python was not found. Install Python 3.12 or newer from https://python.org." }

& $Python.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"
if ($LASTEXITCODE -ne 0) { Fail "Python 3.12 or newer (stable) is required." }

New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
$Launcher = Join-Path $BinDir "pcaid.cmd"
@"
@echo off
set "PYTHONPATH=$Root;%PYTHONPATH%"
"$($Python.Source)" -m pcaid %*
"@ | Set-Content -Encoding ASCII $Launcher

Write-Host "Installed: $Launcher"
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not ($UserPath -split ";" | Where-Object { $_ -ieq $BinDir })) {
    Write-Host "Note: $BinDir is not on your PATH."
    Write-Host "Add it with (new terminals only):"
    Write-Host "  [Environment]::SetEnvironmentVariable('Path', `"$UserPath;$BinDir`", 'User')"
}

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host ""
    Write-Host "Ollama is not installed. It runs the local AI model:"
    Write-Host "  Download: https://ollama.com/download"
    Write-Host "  Start it from the Start menu after installing."
}

Write-Host ""
Write-Host "Next:"
Write-Host "  1. Start Ollama if it is not already running."
Write-Host "  2. Run: pcaid --explain `"describe your problem`""
Write-Host "     (the model is downloaded once and cached; use --unload to free memory)"
Write-Host ""
Write-Host "Tests: cd `"$Root`"; python -m unittest discover -s tests -v"
