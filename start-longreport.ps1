param([string]$Python = '')
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not $Python) {
    $local = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    $Python = if (Test-Path -LiteralPath $local) { $local } else { 'python.exe' }
}
$cache = Join-Path $PSScriptRoot 'runtime\longreport\tmp'
New-Item -ItemType Directory -Force -Path $cache | Out-Null
$env:TEMP = $env:TMP = $cache
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
& $Python -B -c "import lxml.etree, PIL.Image, pypdfium2, sqlite3"
if ($LASTEXITCODE) { throw 'Install longreport/requirements.txt into your local Python environment first.' }
Write-Output 'Open the printed loopback address. Keep this console open. Press Ctrl+C to stop.'
& $Python -B -m longreport
if ($LASTEXITCODE) { throw 'Long report service stopped. Check the console and port 18088.' }
