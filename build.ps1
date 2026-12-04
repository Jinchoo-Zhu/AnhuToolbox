[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Python virtual environment not found: $python"
}

$spec = Join-Path $PSScriptRoot "AnhuToolbox.spec"
if (-not (Test-Path -LiteralPath $spec -PathType Leaf)) {
    throw "PyInstaller spec not found: $spec"
}

Push-Location $PSScriptRoot
try {
    & $python -m PyInstaller --noconfirm --clean $spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller application build failed"
    }
} finally {
    Pop-Location
}

$exe = Join-Path $PSScriptRoot "dist\Anhu百宝箱\Anhu百宝箱.exe"
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    throw "PyInstaller finished without producing: $exe"
}

Write-Host "Application: $exe"
