# isaacsim_playgroud_service Windows entry (PowerShell 5.1+ / 7+).
# Ensures a local uv virtual environment and starts the REST/WS/SSE service + built-in web UI.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

$BindHost = $env:ISAACSIM_SERVICE_HOST
if (-not $BindHost) { $BindHost = "0.0.0.0" }
$Port = $env:ISAACSIM_SERVICE_PORT
if (-not $Port) { $Port = "18100" }

if ($env:ISAACSIM_SERVICE_PYTHON) {
    $Python = $env:ISAACSIM_SERVICE_PYTHON
    if (-not (Test-Path -LiteralPath $Python)) {
        throw "ISAACSIM_SERVICE_PYTHON does not exist: $Python"
    }
} else {
    $Python = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $Python)) {
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            throw "uv not found and local venv is missing: $Python. Install uv (https://docs.astral.sh/uv/) and run 'uv sync --group dev' in $Root."
        }
        Write-Host "[run] creating local virtual environment with uv: $Root\.venv"
        Push-Location -LiteralPath $Root
        try {
            & uv sync --group dev
            if ($LASTEXITCODE -ne 0) {
                throw "uv sync --group dev failed (exit $LASTEXITCODE)"
            }
        } finally {
            Pop-Location
        }
        if (-not (Test-Path -LiteralPath $Python)) {
            throw "Python not found in the created venv: $Python"
        }
    }
}

$Src = Join-Path $Root "src"
if ($env:PYTHONPATH) {
    $env:PYTHONPATH = "$Src;$($env:PYTHONPATH)"
} else {
    $env:PYTHONPATH = $Src
}
if (-not $env:PYTHONUTF8) { $env:PYTHONUTF8 = "1" }

& $Python -m isaacsim_playgroud_service.main --host $BindHost --port $Port @args
exit $LASTEXITCODE
