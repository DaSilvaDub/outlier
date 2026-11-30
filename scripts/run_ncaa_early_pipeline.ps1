<#
.SYNOPSIS
  NCAA Football Early-Bird T-1 Lookahead: tomorrow's board, mispriced, MC sims, baseline snapshots.

.DESCRIPTION
  Scheduled daily at 07:00 PM ET (Sports_NCAA_Early_Pipeline_1900).
  Computes tomorrow's Eastern date, then delegates to cfb-analytics
  run_next_day_pipeline.ps1 (doctor -> schedule -> daily -> board ->
  mispriced -> over-board -> V2 sims -> T-1 baseline snapshots).
  Optionally organizes Desktop locally (no Drive publish).

  This is a provisional advance lookahead — it does NOT publish to Drive.

.PARAMETER Date
  Override the target date YYYY-MM-DD (default: tomorrow in America/New_York).

.PARAMETER WindowDays
  Number of days in CFB slate window to model (default: 5).
#>
[CmdletBinding()]
param(
    [string]$Date = "",
    [int]$WindowDays = 5
)

$ErrorActionPreference = "Stop"
$outlierRepo = "C:\Users\dasil\Dev\GitHub\outlier"
$cfbRepo = "C:\Users\dasil\Dev\GitHub\cfb-analytics"
$python = "C:\Users\dasil\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

function Get-EasternTomorrow {
    try {
        $tz = [TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
        $nowEt = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $tz)
        return $nowEt.AddDays(1).ToString("yyyy-MM-dd")
    }
    catch {
        return (Get-Date).AddDays(1).ToString("yyyy-MM-dd")
    }
}

if (-not $Date) { $Date = Get-EasternTomorrow }

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NCAA Early Pipeline (T-1 advance lookahead) for $Date..."

    # Pre-Flight Storage Check (NCAA-SYS-001)
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NCAA-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting pipeline."
        exit 2
    }

    if (-not (Test-Path $cfbRepo)) {
        throw "cfb-analytics repo not found at $cfbRepo"
    }

    # Stage 1: CFB Early-Bird T-1 pipeline (doctor, schedule, daily, board, mispriced, over-board, V2 sims, T-1 baseline snapshots)
    Write-Output "[$(Get-Date -Format 'o')] Stage 1: Delegating to cfb-analytics run_next_day_pipeline.ps1 for $Date..."
    $nextDayScript = Join-Path $cfbRepo "scripts\run_next_day_pipeline.ps1"
    $nextDayArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $nextDayScript, "-RepoRoot", $cfbRepo, "-Date", $Date, "-WindowDays", $WindowDays, "-SkipDrive")
    & powershell.exe @nextDayArgs
    if ($LASTEXITCODE -ne 0) { throw "cfb-analytics run_next_day_pipeline.ps1 failed with exit code $LASTEXITCODE" }
    Write-Output "[$(Get-Date -Format 'o')] Stage 1 complete."

    # Stage 2: Organize Desktop locally (no Drive publish — advance/provisional only)
    $organizerPy = Join-Path $outlierRepo "scripts\organize_desktop_today.py"
    if (Test-Path -LiteralPath $organizerPy) {
        Write-Output "[$(Get-Date -Format 'o')] Stage 2: Organizing Desktop Today for NCAA (local only)..."
        $organizerArgs = @($organizerPy, "--sport", "NCAA", "--date", $Date, "--skip-drive")
        & $python @organizerArgs
        if ($LASTEXITCODE -ne 0) { throw "organize_desktop_today.py failed with exit code $LASTEXITCODE" }
        Write-Output "[$(Get-Date -Format 'o')] Stage 2 complete."
    }

    # Stage 3: Snapshot all NCAA data to Desktop\NCAA REPO
    Write-Output "[$(Get-Date -Format 'o')] Stage 3: Snapshotting NCAA data to Desktop..."
    $snapshotScript = Join-Path $outlierRepo "scripts\snapshot_ncaa_repo.ps1"
    $snapshotArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $snapshotScript, "-Date", $Date, "-Label", "early")
    & powershell.exe @snapshotArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "snapshot_ncaa_repo.ps1 exited with code $LASTEXITCODE; pipeline data is still valid."
    }

    Write-Output "[$(Get-Date -Format 'o')] NCAA Early Pipeline completed successfully for $Date (advance/provisional - not published to Drive)."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NCAA Early Pipeline failed: $_"
    exit 1
}
