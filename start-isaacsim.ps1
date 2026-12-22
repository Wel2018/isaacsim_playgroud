# Manually start Isaac Sim on Windows with the isaacsim.playgroud extension enabled.
# Useful for external sessions: the Kit extension registers a heartbeat with the service,
# so the session is discovered by the built-in web UI without /runtime/start.
param(
    [string]$SessionId = "cell-a",
    [string]$ServiceUrl = "",
    [switch]$Headless,
    [string]$IsaacRoot = ""
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not $IsaacRoot) { $IsaacRoot = $env:ISAAC_SIM_ROOT }
if (-not $IsaacRoot) { $IsaacRoot = "D:\wk\dev\nv\isaac-sim-standalone-6.2.0-windows-x86_64" }

$Launcher = Join-Path $IsaacRoot "isaac-sim.bat"
if (-not (Test-Path -LiteralPath $Launcher)) {
    throw "Isaac Sim launcher not found: $Launcher. Set ISAAC_SIM_ROOT or pass -IsaacRoot."
}

if (-not $ServiceUrl) { $ServiceUrl = $env:ISAACSIM_SERVICE_URL }
if (-not $ServiceUrl) {
    $Port = $env:ISAACSIM_SERVICE_PORT
    if (-not $Port) { $Port = "18100" }
    $ServiceUrl = "http://127.0.0.1:$Port"
}

$ExtFolder = Join-Path $Root "src\isaacsim_playgroud_service\kitside\exts"
$DataDir = Join-Path $ExtFolder "isaacsim.playgroud\data"
$FontPath = Join-Path $DataDir "pnp_font.ttf"
$GlyphPath = Join-Path $DataDir "cjk_glyphs.txt"

$env:ISAACSIM_SESSION_ID = $SessionId
$env:ISAACSIM_SERVICE_URL = $ServiceUrl.TrimEnd("/")
$env:ISAACSIM_LIVE_MODE = "external"
$env:ISAACSIM_SERVICE_SESSIONS_DIR = Join-Path $Root "data\sessions"

$IsaacArgs = @()
if ($Headless) { $IsaacArgs += "--no-window" }
$IsaacArgs += @("--ext-folder", $ExtFolder, "--enable", "isaacsim.playgroud")
if (Test-Path -LiteralPath $FontPath) {
    $IsaacArgs += "--/app/font/customFontPath=$FontPath"
}
if (Test-Path -LiteralPath $GlyphPath) {
    $IsaacArgs += "--/app/font/customRegionFiles=[$GlyphPath]"
}

Write-Host "[start-isaacsim] session=$SessionId service=$($env:ISAACSIM_SERVICE_URL) headless=$Headless"
Write-Host "[start-isaacsim] $Launcher $($IsaacArgs -join ' ')"
& $Launcher @IsaacArgs
exit $LASTEXITCODE
