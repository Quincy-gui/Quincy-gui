param([string]$Python = '', [switch]$CheckConfig)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$configFile = Join-Path $PSScriptRoot 'config.local.json'
if (-not $Python -and (Test-Path -LiteralPath $configFile -PathType Leaf)) {
    try {
        $Python = (Get-Content -LiteralPath $configFile -Raw -Encoding UTF8 | ConvertFrom-Json).python_path
    } catch {
        throw 'Invalid config.local.json. Check UTF-8 and JSON syntax.'
    }
    if ($Python) {
        if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Check python_path in config.local.json.' }
        $Python = (Resolve-Path -LiteralPath $Python).Path
    }
}
if (-not $Python) {
    $local = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    $Python = if (Test-Path -LiteralPath $local) { $local } else { 'python.exe' }
}
$cache = Join-Path $PSScriptRoot 'runtime\longreport\tmp'
New-Item -ItemType Directory -Force -Path $cache | Out-Null
$env:TEMP = $env:TMP = $cache
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:HF_HUB_OFFLINE = '1'
$env:HF_HUB_DISABLE_TELEMETRY = '1'
$env:HF_HUB_DISABLE_PROGRESS_BARS = '1'
$env:HF_HOME = $env:TORCH_HOME = $cache
$env:OMP_NUM_THREADS = '4'
& $Python -B -c "import lxml.etree, PIL.Image, pypdfium2, sqlite3"
if ($LASTEXITCODE) { throw 'Install longreport/requirements.txt into your local Python environment first.' }
if ($CheckConfig) {
    & $Python -B -m longreport --check-config
    if ($LASTEXITCODE) { throw 'Check config.local.json.' }
    return
}
Write-Output 'Open the printed loopback address. Keep this console open. Press Ctrl+C to stop.'
& $Python -B -m longreport
if ($LASTEXITCODE) { throw 'Long report service stopped. Check configuration and port availability.' }
