<#
.SYNOPSIS
  NFL Weekly Master Run: nflverse tape refresh, power rankings, best bets, game scripts, Drive publish.

.DESCRIPTION
  Scheduled daily at 08:00 AM ET (Sports_NFL_Full_Pipeline_0800).
  Runs the core NFL pipeline with --refresh-tape and --generate-game-script,
  then delegates to refresh_nfl_pack.ps1 with -SkipPipeline (since the
  pipeline already ran with the full flags) and runs the Drive organizer.

.PARAMETER Date
  Slate date YYYY-MM-DD (default: current America/New_York calendar date).

.PARAMETER SkipDrive
  Pass through to run_nfl_pack_refresh.ps1 to skip Drive publish.
#>
[CmdletBinding()]
param(
    [string]$Date = "",
    [switch]$SkipDrive
)

$ErrorActionPreference = "Stop"
$outlierRepo = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }
# Scheduled runs publish NFL reports to an untracked folder so they never dirty the canonical checkout.
if (-not $env:OUTLIER_NFL_REPORTS_DIR) { $env:OUTLIER_NFL_REPORTS_DIR = Join-Path $outlierRepo "reports\NFL_generated" }
$python = "C:\Users\dasil\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

function Get-EasternDateString {
    try {
        $tz = [TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
        return [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $tz).ToString("yyyy-MM-dd")
    }
    catch {
        return (Get-Date).ToString("yyyy-MM-dd")
    }
}

if (-not $Date) { $Date = Get-EasternDateString }

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NFL Full Pipeline for $Date..."

    # Pre-Flight Storage Check
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NFL-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting pipeline."
        exit 2
    }

    Set-Location -LiteralPath $outlierRepo

    # Stage 1: Core NFL pipeline with tape refresh and game script generation
    Write-Output "[$(Get-Date -Format 'o')] Stage 1: Running outlier_nfl.pipeline --date $Date --refresh-tape --generate-game-script..."
    & $python -m outlier_nfl.pipeline --date $Date --refresh-tape --generate-game-script
    if ($LASTEXITCODE -ne 0) { throw "outlier_nfl.pipeline failed with exit code $LASTEXITCODE" }
    Write-Output "[$(Get-Date -Format 'o')] Stage 1 complete."

    # Stage 2: Pack refresh (export + filter + publish) — pipeline already ran, so -SkipPipeline
    # Call refresh_nfl_pack.ps1 directly (not the runner) so we can pass -SkipPipeline.
    Write-Output "[$(Get-Date -Format 'o')] Stage 2: Delegating to refresh_nfl_pack.ps1 -SkipPipeline..."
    $refreshScript = Join-Path $outlierRepo "scripts\refresh_nfl_pack.ps1"
    $refreshArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $refreshScript, "-SkipPipeline")
    if ($Date) { $refreshArgs += @("-Date", $Date) }
    if ($SkipDrive) { $refreshArgs += @("-SkipDrive") }
    & powershell.exe @refreshArgs
    if ($LASTEXITCODE -eq 4) {
        Write-Output "[$(Get-Date -Format 'o')] NFL-NO-SLATE: no rows to publish for $Date; skipping Drive staging. Not an error."
        exit 0
    }
    if ($LASTEXITCODE -ne 0) { throw "refresh_nfl_pack.ps1 failed with exit code $LASTEXITCODE" }
    Write-Output "[$(Get-Date -Format 'o')] Stage 2 complete."

    # Stage 3: Drive organizer (unless -SkipDrive)
    if (-not $SkipDrive) {
        Write-Output "[$(Get-Date -Format 'o')] Stage 3: Staging NFL Fresh_Data to Drive..."
        $organizerArgs = @((Join-Path $outlierRepo "scripts\organize_desktop_today.py"), "--sport", "NFL")
        if ($Date) { $organizerArgs += @("--date", $Date) }
        & $python @organizerArgs
        if ($LASTEXITCODE -ne 0) { throw "organize_desktop_today.py failed with exit code $LASTEXITCODE" }
        Write-Output "[$(Get-Date -Format 'o')] Stage 3 complete."
    }

    Write-Output "[$(Get-Date -Format 'o')] NFL Full Pipeline completed successfully for $Date."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NFL Full Pipeline failed: $_"
    exit 1
}
