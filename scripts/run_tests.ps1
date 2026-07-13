$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
& (Join-Path $PSScriptRoot "run_dataset.ps1") --help | Out-Null

$PythonExe = $env:CYLINDER_PYTHON
if (-not $PythonExe) {
    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($PythonCommand) {
        $PythonExe = $PythonCommand.Source
    } elseif (Test-Path -LiteralPath "C:\ProgramData\anaconda3\python.exe") {
        $PythonExe = "C:\ProgramData\anaconda3\python.exe"
    }
}
if (-not $PythonExe) {
    throw "Python not found. Set CYLINDER_PYTHON first."
}

Push-Location $ProjectRoot
try {
    & $PythonExe -m pytest -q
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
