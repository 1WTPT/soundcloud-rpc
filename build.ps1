[CmdletBinding()]
param([string]$Python)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    if (!$Python) {
        py -3.12 -m venv .venv
        if ($LASTEXITCODE) {throw 'Install Python 3.12 x64'}
        $Python = (Resolve-Path -LiteralPath '.venv\Scripts\python.exe').ProviderPath
        & $Python -m pip install -r requirements-build.txt
        if ($LASTEXITCODE) {throw 'Could not install build dependencies'}
    }
    & $Python -c "import sys; assert sys.platform=='win32' and sys.maxsize>2**32 and sys.version_info[:2]==(3,12)"
    if ($LASTEXITCODE) {throw 'Windows with Python 3.12 x64 is required'}
    & $Python -B -m unittest discover -s tests -v
    if ($LASTEXITCODE) {throw 'Python tests failed'}
    & node --test tests/reader.test.cjs
    if ($LASTEXITCODE) {throw 'Reader tests failed'}
    & $Python -B scripts/package.py
    if ($LASTEXITCODE) {throw 'Packaging failed'}
    $driver = Get-AuthenticodeSignature -LiteralPath 'build\payload\WinDivert64.sys'
    if ($driver.Status -ne 'Valid') {throw "Driver signature status $($driver.Status)"}
    Write-Output 'Ready: dist\SoundCloudRPC.exe'
} finally {
    Pop-Location
}
