#Requires -Version 5.1
<#
.SYNOPSIS
  TokenSpring one-command installer & launcher for Windows 10/11.
.EXAMPLE
  irm https://raw.githubusercontent.com/diankourenxia/tokenspring/main/scripts/install.ps1 | iex
#>

$ErrorActionPreference = "Stop"
$RepoUrl = if ($env:TOKENSPRING_REPO) { $env:TOKENSPRING_REPO } else { "https://github.com/diankourenxia/tokenspring.git" }
$InstallDir = if ($env:TOKENSPRING_DIR) { $env:TOKENSPRING_DIR } else { Join-Path $HOME ".tokenspring\app" }
$Port = if ($env:TOKENSPRING_PORT) { $env:TOKENSPRING_PORT } else { "8789" }

Write-Host "==> Installing TokenSpring to $InstallDir ..." -ForegroundColor Cyan

$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
  Write-Error "Python 3.10+ not found. Install Python from https://python.org or download tokenspring-windows-x64.exe from GitHub Releases."
  exit 1
}

New-Item -ItemType Directory -Force -Path (Split-Path $InstallDir -Parent) | Out-Null
if (Test-Path (Join-Path $InstallDir ".git")) {
  git -C $InstallDir pull --ff-only
} else {
  git clone --depth 1 $RepoUrl $InstallDir
}

# Create a convenient Desktop / Start launcher batch file
$Launcher = Join-Path $HOME ".tokenspring\Start-TokenSpring.bat"
@"
@echo off
title TokenSpring Gateway (127.0.0.1:$Port)
cd /d "$InstallDir"
start "" "http://127.0.0.1:$Port/"
python serve.py --host 127.0.0.1 --port $Port
pause
"@ | Set-Content -Encoding ASCII $Launcher

# Create CLI shim in %USERPROFILE%\.local\bin
$BinDir = Join-Path $HOME ".local\bin"
New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
@"
@echo off
python "$InstallDir\scripts\tokenspring_cli.py" %*
"@ | Set-Content -Encoding ASCII (Join-Path $BinDir "tokenspring.cmd")

Write-Host ""
Write-Host "[OK] TokenSpring installed!" -ForegroundColor Green
Write-Host "  Double-click launcher : $Launcher"
Write-Host "  Web Console           : http://127.0.0.1:$Port/"
Write-Host "  OpenAI Base URL       : http://127.0.0.1:$Port/v1"
Write-Host "  Starting TokenSpring now..." -ForegroundColor Yellow

Start-Process -FilePath "python" -ArgumentList "`"$InstallDir\serve.py`" --host 127.0.0.1 --port $Port" -WorkingDirectory $InstallDir
Start-Sleep -Seconds 2
Start-Process "http://127.0.0.1:$Port/"
