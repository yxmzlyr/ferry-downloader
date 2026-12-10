@echo off
setlocal
cd /d "%~dp0"
call "%~dp0cache_env.cmd"

if not exist ".venv\Scripts\python.exe" (
    echo [setup] creating python venv ...
    python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install -q -r server\requirements.txt
)

if not exist "web\dist\index.html" (
    echo [setup] building frontend ...
    pushd web
    call npm install --no-audit --no-fund
    call npm run build
    popd
)

echo [run] desktop window starting ...
".venv\Scripts\python.exe" desktop.py
