<#
.SYNOPSIS
  NBA Master Extraction: team model + prop pipeline + Drive publish.

.DESCRIPTION
  Scheduled daily at 06:00 AM ET (Sports_NBA_Full_Pipeline_0600).
  Delegates to nba_shadow_daily.ps1 (ratings -> capture -> run -> settle -> promote)
  then to run_nba_pack_refresh.ps1 (upstream props -> export nba_only.csv -> injury
  filter -> Drive publish).

.PARAMETER Date
  Slate date YYYY-MM-DD (default: current America/New_York calendar date).

.PARAMETER SkipDrive
  Pass through to run_nba_pack_refresh.ps1 to skip Drive publish.

.PARAMETER Draws
  Monte Carlo simulation draws for the team model (default: 50000).
#>
[CmdletBinding()]
param(
    [string]$Date = "",
    [switch]$SkipDrive,
    [int]$Draws = 50000
)

$ErrorActionPreference = "Stop"
$outlierRepo = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }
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
    Write-Output "[$(Get-Date -Format 'o')] Starting NBA Full Pipeline for $Date..."

    # Pre-Flight Storage Check (NBA-SYS-001)
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NBA-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting pipeline."
        exit 2
    }

    Set-Location -LiteralPath $outlierRepo

    # Stage 1: Team model (ratings -> capture -> run -> settle -> promote)
    Write-Output "[$(Get-Date -Format 'o')] Stage 1: Delegating to nba_shadow_daily.ps1..."
    $shadowScript = Join-Path $outlierRepo "scripts\nba_shadow_daily.ps1"
    $shadowArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $shadowScript, "-Draws", $Draws)
    if ($Date) { $shadowArgs += @("-Date", $Date) }
    & powershell.exe @shadowArgs
    $shadowExit = $LASTEXITCODE
    if ($shadowExit -ne 0) {
        Write-Warning "nba_shadow_daily.ps1 exited with code $shadowExit. Trying the pregame report with its own odds fallback."
    } else {
        Write-Output "[$(Get-Date -Format 'o')] Stage 1 complete."
    }

    # Publish the team pregame baseline before the external prop refresh.
    $pregame = Join-Path $env:USERPROFILE ".gemini\config\skills\nba-master-betting-pipeline\scripts\generate_scheduled_pregame.py"
    $pregameArgs = @($pregame, "--date", $Date, "--draws", $Draws)
    if ($SkipDrive) { $pregameArgs += "--skip-drive" }
    & $python @pregameArgs
    $pregameExit = $LASTEXITCODE
    if ($pregameExit -ne 0) {
        Write-Warning "NBA pregame report publishing exited with code $pregameExit."
    }

    # Stage 2: Prop pipeline (upstream -> export -> injury filter -> Drive publish)
    Write-Output "[$(Get-Date -Format 'o')] Stage 2: Delegating to run_nba_pack_refresh.ps1..."
    $refreshScript = Join-Path $outlierRepo "scripts\run_nba_pack_refresh.ps1"
    $refreshArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $refreshScript)
    if ($Date) { $refreshArgs += @("-Date", $Date) }
    if ($SkipDrive) { $refreshArgs += @("-SkipDrive") }
    & powershell.exe @refreshArgs
    $refreshExit = $LASTEXITCODE
    if ($refreshExit -ne 0) {
        Write-Warning "run_nba_pack_refresh.ps1 exited with code $refreshExit. Snapshotting available outputs."
    } else {
        Write-Output "[$(Get-Date -Format 'o')] Stage 2 complete."
    }

    # Stage 3: Snapshot all NBA data to Desktop\NBA REPO
    Write-Output "[$(Get-Date -Format 'o')] Stage 3: Snapshotting NBA data to Desktop..."
    $snapshotScript = Join-Path $outlierRepo "scripts\snapshot_nba_repo.ps1"
    $snapshotArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $snapshotScript, "-Date", $Date)
    if ($shadowExit -ne 0 -or $pregameExit -ne 0 -or $refreshExit -ne 0) {
        $snapshotArgs += @("-Label", "partial")
    }
    if ($refreshExit -ne 0) { $snapshotArgs += "-SkipPropExports" }
    & powershell.exe @snapshotArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "snapshot_nba_repo.ps1 exited with code $LASTEXITCODE; pipeline data is still valid."
    }
    Write-Output "[$(Get-Date -Format 'o')] Stage 3 complete."

    if ($shadowExit -ne 0 -or $pregameExit -ne 0 -or $refreshExit -ne 0) {
        throw "NBA stages failed (shadow=$shadowExit, pregame report=$pregameExit, prop refresh=$refreshExit)."
    }
    Write-Output "[$(Get-Date -Format 'o')] NBA Full Pipeline completed successfully for $Date."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NBA Full Pipeline failed: $_"
    exit 1
}
