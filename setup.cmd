@echo off
cd /d "%~dp0"
where pwsh >nul 2>nul
if errorlevel 1 (
  echo Install PowerShell 7 first. See README.md.
  pause
  exit /b 1
)
pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
if errorlevel 1 pause
