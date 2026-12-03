@echo off
setlocal
pushd "%~dp0.." || exit /b 1
if not exist ".venv-deepagents\Scripts\python.exe" (
  echo Missing project Python environment: .venv-deepagents
  popd
  exit /b 1
)
if "%~1"=="" (
  ".venv-deepagents\Scripts\python.exe" -m learning_eval.harbor_benchmark --help
) else (
  ".venv-deepagents\Scripts\python.exe" -m learning_eval.harbor_benchmark %*
)
set "bench_result=%errorlevel%"
popd
exit /b %bench_result%
