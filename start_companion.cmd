@echo off
cd /d "%~dp0"
if not exist ".venv-deepagents\Scripts\pythonw.exe" (
  echo Missing .venv-deepagents. See README.md.
  pause
  exit /b 1
)
start "" ".venv-deepagents\Scripts\pythonw.exe" "launch_companion.py"
