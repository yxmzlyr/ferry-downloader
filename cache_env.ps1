# Ferry dev/build cache on D: (dot-source: . .\cache_env.ps1)
$env:FERRY_CACHE_ROOT = if ($env:FERRY_CACHE_ROOT) { $env:FERRY_CACHE_ROOT } else { 'D:\FerryCache' }
foreach ($name in @('pip','npm','playwright','pyinstaller','temp')) {
    $path = Join-Path $env:FERRY_CACHE_ROOT $name
    if (-not (Test-Path -LiteralPath $path)) { New-Item -ItemType Directory -Force -Path $path | Out-Null }
}
$env:PIP_CACHE_DIR = Join-Path $env:FERRY_CACHE_ROOT 'pip'
$env:npm_config_cache = Join-Path $env:FERRY_CACHE_ROOT 'npm'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $env:FERRY_CACHE_ROOT 'playwright'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $env:FERRY_CACHE_ROOT 'pyinstaller'
$env:TEMP = Join-Path $env:FERRY_CACHE_ROOT 'temp'
$env:TMP = $env:TEMP
Write-Host "Ferry cache root: $env:FERRY_CACHE_ROOT"
