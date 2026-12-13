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
. (Join-Path $PSScriptRoot "publication_guards.ps1")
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

    $localOnly = $SkipDrive -or (Test-ScheduledPublicationHold -RepoRoot $outlierRepo -Sport NCAA)
    if (-not $localOnly -and $Date -ne (Get-EasternDateString)) {
        throw "CFB daily publication only supports the current Eastern slate. Use -SkipDrive for a date override."
    }

    function Get-CfbGameCount([string]$SlateDate) {
        $dbPath = Join-Path $cfbRepo "data\cfb.sqlite3"
        if (-not (Test-Path -LiteralPath $dbPath)) { return -1 }
        try {
            $out = & $python -c "import sqlite3, sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('SELECT COUNT(*) FROM games WHERE football_date=?', (sys.argv[2],)).fetchone()[0])" $dbPath $SlateDate 2>$null
            if ($LASTEXITCODE -eq 0 -and ($out | Out-String).Trim() -match '^\d+$') {
                return [int](($out | Out-String).Trim())
            }
        }
        catch {}
        return -1
    }

    # Stage 1: CFB Master V2 daily pipeline (doctor, schedule, daily, settle, board, mispriced, over-board, V2 sims)
    $effectiveDate = $Date
    $refreshScript = Join-Path $PSScriptRoot "refresh_ncaa_pack.ps1"
    $refreshArgs = @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", $refreshScript, "-WindowDays", $WindowDays)
    if ($localOnly) {
        Write-Output "[LOCAL ONLY] Generating NCAA research and staging without Drive publication."
        $refreshArgs += @("-Date", $Date, "-SkipDrive")
    }
    else {
        $dailyScript = Join-Path $cfbRepo "scripts\run_daily_pipeline.ps1"
        & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $dailyScript -RepoRoot $cfbRepo -WindowDays $WindowDays
        if ($LASTEXITCODE -ne 0) { throw "CFB daily producer failed with exit code $LASTEXITCODE" }
        if ((Get-CfbGameCount -SlateDate $Date) -eq 0) {
            $effectiveDate = [DateTime]::ParseExact($Date, "yyyy-MM-dd", [Globalization.CultureInfo]::InvariantCulture).AddDays(1).ToString("yyyy-MM-dd")
            Write-Output "[$(Get-Date -Format 'o')] No CFB games scheduled for $Date; using next day's slate ($effectiveDate)."
        }
        $refreshArgs += @("-Date", $effectiveDate, "-SkipPipeline", "-SkipDrive")
    }

    & powershell.exe @refreshArgs
    if ($LASTEXITCODE -eq 4) {
        Write-Output "[$(Get-Date -Format 'o')] NCAA-NO-SLATE: no rows to publish for this slate; nothing staged or published. Not an error."
        exit 0
    }
    if ($LASTEXITCODE -ne 0) { throw "refresh_ncaa_pack.ps1 failed with exit code $LASTEXITCODE" }

    if ($localOnly -and (Get-CfbGameCount -SlateDate $Date) -eq 0) {
        $effectiveDate = [DateTime]::ParseExact($Date, "yyyy-MM-dd", [Globalization.CultureInfo]::InvariantCulture).AddDays(1).ToString("yyyy-MM-dd")
    }

    # Stage 4: Snapshot all NCAA data to Desktop\NCAA REPO
    Write-Output "[$(Get-Date -Format 'o')] Stage 4: Snapshotting NCAA data to Desktop..."
    $snapshotScript = Join-Path $PSScriptRoot "snapshot_ncaa_repo.ps1"
    $snapshotArgs = @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", $snapshotScript, "-Date", $effectiveDate)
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
