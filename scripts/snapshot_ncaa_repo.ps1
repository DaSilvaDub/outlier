<#
.SYNOPSIS
  Snapshot all NCAA/CFB pipeline data into a timestamped run folder on the Desktop.

.DESCRIPTION
  Creates Desktop\NCAA REPO\NCAA_Pipeline_Run_<date>_<hhmmss>ET\ with a folder
  layout mirroring the NBA and NFL pipeline run snapshots:

    NCAA_Pipeline_Run_2026-11-27_070512ET\
    +-- README.md              # run metadata
    +-- summary.json           # machine-readable run summary
    +-- execution.log          # copy of pipeline log (if available)
    +-- Reports\               # master daily reports + matchup reports from outlier reports\NCAA\
    +-- Audits\                # postgame audits from reports\NCAA\05_Audits\
    +-- Exports\               # ncaafb_only.csv + timestamped variants from data\NCAAFB\exports\
    +-- Pipeline\              # CFB-analytics pipeline outputs (sim JSON, board, mispriced, etc.)
    |   +-- snapshots\         # intraday baseline snapshots (T-1 1800, etc.)
    +-- Database\              # cfb.sqlite3 snapshot

  Called automatically at the end of run_ncaa_full_pipeline.ps1 and
  run_ncaa_early_pipeline.ps1.

.PARAMETER Date
  Slate date YYYY-MM-DD (default: current Eastern date).

.PARAMETER Label
  Optional label appended to the folder name (e.g. "early" for advance runs).

.PARAMETER PipelineLog
  Path to execution log to include in the snapshot.
#>
[CmdletBinding()]
param(
    [string]$Date = "",
    [string]$Label = "",
    [string]$PipelineLog = ""
)

$ErrorActionPreference = "Stop"
$outlierRepo = "C:\Users\dasil\Dev\GitHub\outlier"
$cfbRepo = "C:\Users\dasil\Dev\GitHub\cfb-analytics"

function Get-EasternNow {
    try {
        $tz = [TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
        return [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $tz)
    }
    catch {
        return (Get-Date)
    }
}

$nowEt = Get-EasternNow
if (-not $Date) { $Date = $nowEt.ToString("yyyy-MM-dd") }
$timestamp = $nowEt.ToString("HHmmss")

$folderName = "NCAA_Pipeline_Run_${Date}_${timestamp}ET"
if ($Label) { $folderName = "NCAA_Pipeline_Run_${Date}_${timestamp}ET_${Label}" }

$desktopRoot = if ($env:OUTLIER_SCHEDULED_DESKTOP) { $env:OUTLIER_SCHEDULED_DESKTOP } else { [Environment]::GetFolderPath("Desktop") }
$desktopNcaaRepo = Join-Path $desktopRoot "NCAA REPO"
$runDir = Join-Path $desktopNcaaRepo $folderName

Write-Output "[$(Get-Date -Format 'o')] Snapshot: creating $runDir"
New-Item -ItemType Directory -Path $runDir -Force | Out-Null

function Copy-TreeSafe {
    param(
        [string]$Source,
        [string]$Destination
    )
    if (-not (Test-Path -LiteralPath $Source)) {
        Write-Output "  [skip] Source not found: $Source"
        return 0
    }
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    $count = 0
    Get-ChildItem -LiteralPath $Source -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
        $rel = $_.FullName.Substring($Source.Length)
        $dst = Join-Path $Destination $rel
        $dstDir = Split-Path -Parent $dst
        if (-not (Test-Path -LiteralPath $dstDir)) {
            New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
        }
        Copy-Item -LiteralPath $_.FullName -Destination $dst -Force -ErrorAction SilentlyContinue
        $count++
    }
    return $count
}

$totalFiles = 0

# --- 1. Reports (master daily reports, matchup reports from outlier reports\NCAA) ---
$reportsDir = Join-Path $runDir "Reports"
$repoReports = Join-Path $outlierRepo "reports\NCAA"
if (Test-Path -LiteralPath $repoReports) {
    New-Item -ItemType Directory -Path $reportsDir -Force | Out-Null
    Get-ChildItem -LiteralPath $repoReports -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "${Date}*" -or $_.Name -like "*daily_report*" } |
        ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $reportsDir $_.Name) -Force
            $totalFiles++
        }
    Write-Output "  [ok] Reports"
}

# --- 2. Audits (postgame audits from reports\NCAA\05_Audits) ---
$auditsDir = Join-Path $runDir "Audits"
$repoAudits = Join-Path $outlierRepo "reports\NCAA\05_Audits"
if (Test-Path -LiteralPath $repoAudits) {
    $n = Copy-TreeSafe $repoAudits $auditsDir
    $totalFiles += $n
    Write-Output "  [ok] Audits ($n files)"
}

# --- 3. Exports (ncaafb_only.csv + timestamped variants from data\NCAAFB\exports) ---
$exportsDir = Join-Path $runDir "Exports"
$repoExports = Join-Path $outlierRepo "data\NCAAFB\exports"
if (Test-Path -LiteralPath $repoExports) {
    New-Item -ItemType Directory -Path $exportsDir -Force | Out-Null
    Get-ChildItem -LiteralPath $repoExports -File -ErrorAction SilentlyContinue | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $exportsDir $_.Name) -Force
        $totalFiles++
    }
    Write-Output "  [ok] Exports"
}

# --- 4. Pipeline outputs (cfb-analytics data\reports\<date>\ - sim JSON, board, mispriced, etc.) ---
$pipelineDir = Join-Path $runDir "Pipeline"
$cfbReportDir = Join-Path $cfbRepo "data\reports\$Date"
if (Test-Path -LiteralPath $cfbReportDir) {
    New-Item -ItemType Directory -Path $pipelineDir -Force | Out-Null
    # Copy top-level pipeline files (sim JSON, board reasoning, mispriced, over-board, slate, logs)
    Get-ChildItem -LiteralPath $cfbReportDir -File -ErrorAction SilentlyContinue | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $pipelineDir $_.Name) -Force
        $totalFiles++
    }
    # Copy snapshots subdirectory (intraday baselines)
    $cfbSnapshots = Join-Path $cfbReportDir "snapshots"
    if (Test-Path -LiteralPath $cfbSnapshots) {
        $n = Copy-TreeSafe $cfbSnapshots (Join-Path $pipelineDir "snapshots")
        $totalFiles += $n
        Write-Output "  [ok] Pipeline + snapshots ($n snapshot files)"
    } else {
        Write-Output "  [ok] Pipeline (no snapshots)"
    }
} else {
    Write-Output "  [skip] No cfb-analytics report dir for $Date"
}

# --- 5. Database snapshot (cfb.sqlite3 - skip if too large or missing) ---
$dbPath = Join-Path $cfbRepo "data\cfb.sqlite3"
if (Test-Path -LiteralPath $dbPath) {
    $dbSizeMb = [math]::Round((Get-Item -LiteralPath $dbPath).Length / 1MB, 1)
    if ($dbSizeMb -le 500) {
        $dbDir = Join-Path $runDir "Database"
        New-Item -ItemType Directory -Path $dbDir -Force | Out-Null
        Copy-Item -LiteralPath $dbPath -Destination (Join-Path $dbDir "cfb.sqlite3") -Force
        $totalFiles++
        Write-Output "  [ok] Database ($dbSizeMb MB)"
    } else {
        Write-Output "  [skip] Database too large ($dbSizeMb MB > 500 MB limit) - skipping snapshot"
    }
}

# --- 6. Execution log ---
if ($PipelineLog -and (Test-Path -LiteralPath $PipelineLog)) {
    Copy-Item -LiteralPath $PipelineLog -Destination (Join-Path $runDir "execution.log") -Force
    $totalFiles++
}

# --- 7. summary.json ---
$summary = @{
    date            = $Date
    timestamp_et    = $nowEt.ToString("yyyy-MM-ddTHH:mm:ssK")
    folder          = $folderName
    label           = $Label
    total_files     = $totalFiles
    sources         = @{
        outlier_repo  = $outlierRepo
        cfb_repo      = $cfbRepo
    }
}
$summary | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $runDir "summary.json") -Encoding UTF8

# --- 8. README.md ---
$readme = @"
# NCAA Pipeline Run - $Date

**Timestamp:** $($nowEt.ToString("yyyy-MM-dd HH:mm:ss")) ET
**Label:** $(if ($Label) { $Label } else { "full" })
**Total files:** $totalFiles

## Folder Layout

| Folder | Contents |
|--------|----------|
| ``Reports/`` | Master daily reports, matchup reports |
| ``Audits/`` | Postgame audits (slate + per-game) |
| ``Exports/`` | ncaafb_only.csv + timestamped variants |
| ``Pipeline/`` | CFB-analytics outputs (sim JSON, board reasoning, mispriced, over-board, slate) |
| ``Pipeline/snapshots/`` | Intraday baseline snapshots (T-1 1800 etc.) |
| ``Database/`` | cfb.sqlite3 snapshot (if under 500 MB) |

Generated automatically by ``snapshot_ncaa_repo.ps1``.
"@
Set-Content -LiteralPath (Join-Path $runDir "README.md") -Value $readme -Encoding UTF8

Write-Output "[$(Get-Date -Format 'o')] Snapshot complete: $totalFiles files -> $runDir"
