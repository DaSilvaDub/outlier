<#
.SYNOPSIS
  NCAA Football Master V2 Run: daily ingest, board reasoning, 50k MC sims, pack export, Drive publish.

.DESCRIPTION
  Scheduled daily at 07:00 AM ET (Sports_NCAA_Full_Pipeline_0700).
  Delegates to cfb-analytics run_daily_pipeline.ps1 (doctor -> schedule -> daily
  -> settle -> board -> mispriced -> over-board -> V2 sims -> Drive sync),
  then to refresh_ncaa_pack.ps1 with -SkipPipeline (pipeline already ran;
  just export ncaafb_only.csv + publish).

.PARAMETER Date
  Slate date YYYY-MM-DD (default: current America/New_York calendar date).

.PARAMETER SkipDrive
  Skip Google Drive publication (local staging still runs).

.PARAMETER WindowDays
  Number of days in CFB slate window to model (default: 5).
#>
[CmdletBinding()]
param(
    [string]$Date = "",
    [switch]$SkipDrive,
    [int]$WindowDays = 5
)

$ErrorActionPreference = "Stop"
$outlierRepo = "C:\Users\dasil\Dev\GitHub\outlier"
$cfbRepo = "C:\Users\dasil\Dev\GitHub\cfb-analytics"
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
    Write-Output "[$(Get-Date -Format 'o')] Starting NCAA Full Pipeline for $Date..."

    # Pre-Flight Storage Check
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NCAA-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting pipeline."
        exit 2
    }

    if (-not (Test-Path $cfbRepo)) {
        throw "cfb-analytics repo not found at $cfbRepo"
    }

    # Stage 1: CFB Master V2 daily pipeline (doctor, schedule, daily, settle, board, mispriced, over-board, V2 sims)
    Write-Output "[$(Get-Date -Format 'o')] Stage 1: Delegating to cfb-analytics run_daily_pipeline.ps1..."
    $dailyScript = Join-Path $cfbRepo "scripts\run_daily_pipeline.ps1"
    $dailyArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $dailyScript, "-RepoRoot", $cfbRepo, "-WindowDays", $WindowDays)
    & powershell.exe @dailyArgs
    if ($LASTEXITCODE -ne 0) { throw "cfb-analytics run_daily_pipeline.ps1 failed with exit code $LASTEXITCODE" }
    Write-Output "[$(Get-Date -Format 'o')] Stage 1 complete."

    # Stage 2: Pack refresh (export ncaafb_only.csv + injury/Desktop staging + Drive publish)
    # Pipeline already ran in Stage 1, so pass -SkipPipeline.
    Write-Output "[$(Get-Date -Format 'o')] Stage 2: Delegating to refresh_ncaa_pack.ps1 -SkipPipeline..."
    $refreshScript = Join-Path $outlierRepo "scripts\refresh_ncaa_pack.ps1"
    $refreshArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $refreshScript, "-SkipPipeline")
    if ($Date) { $refreshArgs += @("-Date", $Date) }
    if ($SkipDrive) { $refreshArgs += @("-SkipDrive") }
    & powershell.exe @refreshArgs
    if ($LASTEXITCODE -eq 4) {
        Write-Output "[$(Get-Date -Format 'o')] NCAA-NO-SLATE: no rows to publish for $Date; skipping Drive staging and snapshot. Not an error."
        exit 0
    }
    if ($LASTEXITCODE -ne 0) { throw "refresh_ncaa_pack.ps1 failed with exit code $LASTEXITCODE" }
    Write-Output "[$(Get-Date -Format 'o')] Stage 2 complete."

    # Stage 3: Drive organizer (unless -SkipDrive)
    if (-not $SkipDrive) {
        Write-Output "[$(Get-Date -Format 'o')] Stage 3: Staging NCAA Fresh_Data to Drive..."
        $organizerArgs = @((Join-Path $outlierRepo "scripts\organize_desktop_today.py"), "--sport", "NCAA")
        if ($Date) { $organizerArgs += @("--date", $Date) }
        & $python @organizerArgs
        if ($LASTEXITCODE -ne 0) { throw "organize_desktop_today.py failed with exit code $LASTEXITCODE" }
        Write-Output "[$(Get-Date -Format 'o')] Stage 3 complete."
    }

    # Stage 4: Snapshot all NCAA data to Desktop\NCAA REPO
    Write-Output "[$(Get-Date -Format 'o')] Stage 4: Snapshotting NCAA data to Desktop..."
    $snapshotScript = Join-Path $outlierRepo "scripts\snapshot_ncaa_repo.ps1"
    $snapshotArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $snapshotScript, "-Date", $Date)
    & powershell.exe @snapshotArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "snapshot_ncaa_repo.ps1 exited with code $LASTEXITCODE; pipeline data is still valid."
    }

    Write-Output "[$(Get-Date -Format 'o')] NCAA Full Pipeline completed successfully for $Date."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NCAA Full Pipeline failed: $_"
    exit 1
}
