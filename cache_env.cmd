@echo off
rem Ferry dev/build cache root (ASCII path avoids cmd code page issues)
set "FERRY_CACHE_ROOT=D:\FerryCache"
if not exist "%FERRY_CACHE_ROOT%" mkdir "%FERRY_CACHE_ROOT%"
for %%d in (pip npm playwright pyinstaller temp) do (
    if not exist "%FERRY_CACHE_ROOT%\%%d" mkdir "%FERRY_CACHE_ROOT%\%%d"
)
set "PIP_CACHE_DIR=%FERRY_CACHE_ROOT%\pip"
set "npm_config_cache=%FERRY_CACHE_ROOT%\npm"
set "PLAYWRIGHT_BROWSERS_PATH=%FERRY_CACHE_ROOT%\playwright"
set "PYINSTALLER_CONFIG_DIR=%FERRY_CACHE_ROOT%\pyinstaller"
set "TEMP=%FERRY_CACHE_ROOT%\temp"
set "TMP=%TEMP%"
