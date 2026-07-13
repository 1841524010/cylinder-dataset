param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$DatasetArgs
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Entrypoint = Join-Path $ProjectRoot "run_dataset.py"

$PythonExe = $env:CYLINDER_PYTHON
if (-not $PythonExe) {
    $PythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if ($PythonCommand) {
        $PythonExe = $PythonCommand.Source
    }
}
if (-not $PythonExe) {
    $AnacondaPython = "C:\ProgramData\anaconda3\python.exe"
    if (Test-Path -LiteralPath $AnacondaPython) {
        $PythonExe = $AnacondaPython
    }
}
if (-not $PythonExe -or -not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python not found. Set CYLINDER_PYTHON to the intended Python 3.10+ interpreter."
}

& $PythonExe $Entrypoint @DatasetArgs
exit $LASTEXITCODE
