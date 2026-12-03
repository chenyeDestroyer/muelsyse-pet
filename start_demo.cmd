@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv-deepagents\Scripts\python.exe" (
  echo Run setup.cmd -Demo first.
  pause
  exit /b 1
)
set PET_STORAGE_BACKEND=sqlite
".venv-deepagents\Scripts\python.exe" -X utf8 web_main.py --demo
if errorlevel 1 pause
