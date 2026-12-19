<#
.SYNOPSIS
  Snapshot all NBA pipeline data into a timestamped run folder on the Desktop.

.DESCRIPTION
  Creates Desktop\NBA REPO\NBA_Pipeline_Run_<date>_<hhmmss>ET\ with a folder
  layout mirroring the NFL pipeline run snapshots:

    NBA_Pipeline_Run_2026-11-26_063012ET\
    ├── README.md              # run metadata
    ├── summary.json           # machine-readable run summary
    ├── execution.log          # copy of pipeline log (if available)
    ├── Reports\               # matchup master reports from reports\NBA\
    ├── Exports\               # nba_only.csv, prop edges, filter summaries
    ├── Raw_Outputs\           # upstream evidence (prop_edges_latest, registry)
    ├── run\                   # full data\NBA tree (exports, model, runs, team)
    │   └── NBA\
    │       ├── exports\
    │       ├── model\
    │       ├── runs\
    │       └── team\
    ├── Bundles\               # this slate's team + capture run bundles only
    │   ├── capture\
    │   └── team\
    └── Ledger\                # ledger_pointer.json (or full copy with -IncludeLedger)

  Called automatically at the end of run_nba_full_pipeline.ps1 and
  run_nba_early_pipeline.ps1.

  Disk budget: earlier versions copied the whole shadow ledger (~3 GB) and every
  historical bundle into every snapshot, twice a day (~10 GB/day). Snapshots now
  hold only this slate's bundles plus a ledger pointer, and folders older than
  -RetainDays are removed. The live ledger and bundles in outlier_nba_data are
  the source of truth and are never touched.

.PARAMETER Date
  Slate date YYYY-MM-DD (default: current Eastern date).

.PARAMETER Label
  Optional label appended to the folder name (e.g. "early" for advance runs).

.PARAMETER PipelineLog
  Path to execution log to include in the snapshot.

.PARAMETER IncludeLedger
  Copy the full feedback.sqlite3 into Ledger\ (old behaviour). Default writes
  only Ledger\ledger_pointer.json.

.PARAMETER RetainDays
  Remove NBA_Pipeline_Run_* folders under the output root whose run date is
  older than this many days. Nonempty runs require matching summary.json
  metadata. Linked trees are skipped. 0 disables retention. Default 30.

.PARAMETER OutputRoot
  Folder that receives the run folders (default: Desktop\NBA REPO).
#>
[CmdletBinding()]
param(
    [string]$Date = "",
    [string]$Label = "",
    [string]$PipelineLog = "",
    [switch]$SkipPropExports,
    [switch]$IncludeLedger,
    [int]$RetainDays = 30,
    [string]$OutputRoot = ""
)

$ErrorActionPreference = "Stop"
$outlierRepo = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }
$nbaDataDir = if ($env:OUTLIER_NBA_DATA_DIR) { $env:OUTLIER_NBA_DATA_DIR } else { Join-Path $env:USERPROFILE 'outlier_nba_data' }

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

$folderName = "NBA_Pipeline_Run_${Date}_${timestamp}ET"
if ($Label) { $folderName = "NBA_Pipeline_Run_${Date}_${timestamp}ET_${Label}" }

$desktopNbaRepo = if ($OutputRoot) { $OutputRoot } else { Join-Path ([Environment]::GetFolderPath("Desktop")) "NBA REPO" }
$runDir = Join-Path $desktopNbaRepo $folderName

Write-Output "[$(Get-Date -Format 'o')] Snapshot: creating $runDir"
try {
    New-Item -ItemType Directory -Path $runDir -Force | Out-Null
} catch {
    if ($OutputRoot) { throw }
    $desktopNbaRepo = Join-Path $env:USERPROFILE "Desktop\NBA REPO"
    $runDir = Join-Path $desktopNbaRepo $folderName
    Write-Warning "Synced Desktop unavailable. Creating NBA snapshot at $runDir."
    New-Item -ItemType Directory -Path $runDir -Force | Out-Null
}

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

function Copy-FileSafe {
    param(
        [string]$Source,
        [string]$Destination
    )
    if (-not (Test-Path -LiteralPath $Source)) { return $false }
    $dstDir = Split-Path -Parent $Destination
    if (-not (Test-Path -LiteralPath $dstDir)) {
        New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
    }
    Copy-Item -LiteralPath $Source -Destination $Destination -Force -ErrorAction SilentlyContinue
    return $true
}

$totalFiles = 0

# --- 1. Reports (matchup masters, daily reports from reports\NBA) ---
$reportsDir = Join-Path $runDir "Reports"
$repoReports = Join-Path $outlierRepo "reports\NBA"
if (Test-Path -LiteralPath $repoReports) {
    # Copy today's reports + recent daily reports
    New-Item -ItemType Directory -Path $reportsDir -Force | Out-Null
    Get-ChildItem -LiteralPath $repoReports -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "${Date}*" -or $_.Name -like "*daily_report*" } |
        ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $reportsDir $_.Name) -Force
            $totalFiles++
        }
    # Copy Audits subfolder if present
    $auditsDir = Join-Path $repoReports "05_Audits"
    if (Test-Path -LiteralPath $auditsDir) {
        $n = Copy-TreeSafe $auditsDir (Join-Path $reportsDir "05_Audits")
        $totalFiles += $n
    }
    Write-Output "  [ok] Reports"
}

# The slate CLI stores its dated report and price receipt outside the repo.
$localReports = Join-Path $nbaDataDir "reports"
if (Test-Path -LiteralPath $localReports) {
    foreach ($pattern in @("NBA_Master_Report_${Date}_*.md", "nba_master_${Date}_*.json", "market_prices_${Date}_*.json")) {
        Get-ChildItem -LiteralPath $localReports -Filter $pattern -File | ForEach-Object {
            if (Copy-FileSafe $_.FullName (Join-Path $reportsDir $_.Name)) { $totalFiles++ }
        }
    }
}

# --- 2. Exports (nba_only.csv, prop edges, filter summaries) ---
$exportsDir = Join-Path $runDir "Exports"
$repoExports = Join-Path $outlierRepo "data\NBA\exports"
if (-not $SkipPropExports -and (Test-Path -LiteralPath $repoExports)) {
    New-Item -ItemType Directory -Path $exportsDir -Force | Out-Null
    Get-ChildItem -LiteralPath $repoExports -File -ErrorAction SilentlyContinue | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $exportsDir $_.Name) -Force
        $totalFiles++
    }
    Write-Output "  [ok] Exports"
}

# --- 3. Raw_Outputs (upstream evidence refresh) ---
$rawDir = Join-Path $runDir "Raw_Outputs"
$upstreamDir = Join-Path $repoExports "upstream_$Date"
if (-not $SkipPropExports -and (Test-Path -LiteralPath $upstreamDir)) {
    $n = Copy-TreeSafe $upstreamDir $rawDir
    $totalFiles += $n
    Write-Output "  [ok] Raw_Outputs ($n files)"
}

# --- 4. run\NBA — full data\NBA tree (exports, model, runs, team) ---
$runDataDir = Join-Path $runDir "run\NBA"
$repoNbaData = Join-Path $outlierRepo "data\NBA"
foreach ($sub in @("exports", "model", "runs", "team")) {
    if ($SkipPropExports -and $sub -eq "exports") { continue }
    $src = Join-Path $repoNbaData $sub
    if (Test-Path -LiteralPath $src) {
        $n = Copy-TreeSafe $src (Join-Path $runDataDir $sub)
        $totalFiles += $n
        Write-Output "  [ok] run\NBA\$sub ($n files)"
    }
}

# --- 5. Bundles (this slate's capture + team run bundles from outlier_nba_data) ---
# Only run folders named for the slate date, or written in the last 24h, are
# copied. The full history stays in outlier_nba_data\bundles.
$bundlesDir = Join-Path $runDir "Bundles"
$nbaBundles = Join-Path $nbaDataDir "bundles"
$recentCutoff = (Get-Date).AddHours(-24)
if (Test-Path -LiteralPath $nbaBundles) {
    foreach ($sub in @("capture", "team")) {
        $runsSrc = Join-Path $nbaBundles "$sub\runs"
        if (-not (Test-Path -LiteralPath $runsSrc)) { continue }
        $n = 0
        Get-ChildItem -LiteralPath $runsSrc -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like "${Date}*" -or $_.LastWriteTime -ge $recentCutoff } |
            ForEach-Object {
                $n += Copy-TreeSafe $_.FullName (Join-Path $bundlesDir "$sub\runs\$($_.Name)")
            }
        $totalFiles += $n
        Write-Output "  [ok] Bundles\$sub ($n files, slate-scoped)"
    }
}

# --- 6. Ledger (pointer by default; full copy only with -IncludeLedger) ---
$ledgerDir = Join-Path $runDir "Ledger"
$ledgerPath = Join-Path $nbaDataDir "ledger\feedback.sqlite3"
if (Test-Path -LiteralPath $ledgerPath) {
    New-Item -ItemType Directory -Path $ledgerDir -Force | Out-Null
    if ($IncludeLedger) {
        Copy-Item -LiteralPath $ledgerPath -Destination (Join-Path $ledgerDir "feedback.sqlite3") -Force
        Write-Output "  [ok] Ledger (full copy)"
    } else {
        $ledgerItem = Get-Item -LiteralPath $ledgerPath
        @{
            path           = $ledgerItem.FullName
            bytes          = $ledgerItem.Length
            last_write_utc = $ledgerItem.LastWriteTimeUtc.ToString("o")
            note           = "Live ledger not copied (disk budget). Re-run with -IncludeLedger for a full copy."
        } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $ledgerDir "ledger_pointer.json") -Encoding UTF8
        Write-Output "  [ok] Ledger (pointer)"
    }
    $totalFiles++
}

# --- 7. Model snapshot (nba_team_model.json etc.) ---
$modelSrc = Join-Path $nbaDataDir "model"
if (Test-Path -LiteralPath $modelSrc) {
    $n = Copy-TreeSafe $modelSrc (Join-Path $runDir "Model")
    $totalFiles += $n
    Write-Output "  [ok] Model ($n files)"
}

# --- 8. Store snapshot (nba_games.sqlite3) ---
$storePath = Join-Path $nbaDataDir "store\nba_games.sqlite3"
if (Test-Path -LiteralPath $storePath) {
    $storeDir = Join-Path $runDir "Store"
    New-Item -ItemType Directory -Path $storeDir -Force | Out-Null
    Copy-Item -LiteralPath $storePath -Destination (Join-Path $storeDir "nba_games.sqlite3") -Force
    $totalFiles++
    Write-Output "  [ok] Store"
}

# --- 9. Execution log ---
if ($PipelineLog -and (Test-Path -LiteralPath $PipelineLog)) {
    Copy-Item -LiteralPath $PipelineLog -Destination (Join-Path $runDir "execution.log") -Force
    $totalFiles++
}

# --- 10. summary.json ---
$summary = @{
    date            = $Date
    timestamp_et    = $nowEt.ToString("yyyy-MM-ddTHH:mm:ssK")
    folder          = $folderName
    label           = $Label
    total_files     = $totalFiles
    sources         = @{
        outlier_repo  = $outlierRepo
        nba_data_dir  = $nbaDataDir
    }
}
$summary | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $runDir "summary.json") -Encoding UTF8

# --- 11. README.md ---
$readme = @"
# NBA Pipeline Run — $Date

**Timestamp:** $($nowEt.ToString("yyyy-MM-dd HH:mm:ss")) ET
**Label:** $(if ($Label) { $Label } else { "full" })
**Total files:** $totalFiles

## Folder Layout

| Folder | Contents |
|--------|----------|
| ``Reports/`` | Matchup master reports, daily reports, audits |
| ``Exports/`` | nba_only.csv, prop edges, filter summaries |
| ``Raw_Outputs/`` | Upstream evidence (prop_edges_latest, registry) |
| ``run/NBA/`` | Full data/NBA tree (exports, model, runs, team) |
| ``Bundles/`` | This slate's team + capture run bundles |
| ``Ledger/`` | ledger_pointer.json (full feedback.sqlite3 only with -IncludeLedger) |
| ``Model/`` | Fitted model parameters |
| ``Store/`` | Games store (nba_games.sqlite3) |

Generated automatically by ``snapshot_nba_repo.ps1``.
"@
Set-Content -LiteralPath (Join-Path $runDir "README.md") -Value $readme -Encoding UTF8

Write-Output "[$(Get-Date -Format 'o')] Snapshot complete: $totalFiles files -> $runDir"

# --- 12. Retention: drop only verified snapshots and empty expired run folders ---
function Test-UnsafeSnapshotLink {
    param([IO.FileSystemInfo]$Item)
    if (-not ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
    if ($env:OS -ne 'Windows_NT') { return $true }
    # OneDrive marks ordinary cloud folders as reparse points too. Allow only
    # IO_REPARSE_TAG_CLOUD and CLOUD_1 through CLOUD_F, never junctions or symlinks.
    if (-not ('SnapshotCloudTag' -as [type])) {
        Add-Type -ErrorAction Stop -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class SnapshotCloudTag {
    [StructLayout(LayoutKind.Explicit, Size = 592)]
    private struct FindData {
        [FieldOffset(36)] public uint dwReserved0; // WIN32_FIND_DATAW reparse tag
    }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr FindFirstFileW(string path, out FindData data);
    [DllImport("kernel32.dll")]
    private static extern bool FindClose(IntPtr handle);
    public static bool IsCloud(string path) {
        FindData data;
        IntPtr handle = FindFirstFileW(path, out data);
        if (handle == new IntPtr(-1)) return false;
        FindClose(handle);
        return (data.dwReserved0 & 0xffff0fffU) == 0x9000001aU;
    }
}
"@
    }
    return -not [SnapshotCloudTag]::IsCloud($Item.FullName)
}

function Test-SnapshotTree {
    param([IO.DirectoryInfo]$Directory)
    # Walk one level at a time to avoid following links in Windows PowerShell.
    foreach ($item in $Directory.EnumerateFileSystemInfos()) {
        if (Test-UnsafeSnapshotLink $item) { return $false }
        if ($item -is [IO.DirectoryInfo] -and -not (Test-SnapshotTree $item)) { return $false }
    }
    return $true
}

if ($RetainDays -gt 0) {
    $cutoffDate = $nowEt.Date.AddDays(-$RetainDays)
    $currentRun = (Get-Item -LiteralPath $runDir).FullName
    $root = Get-Item -LiteralPath $desktopNbaRepo
    if (Test-UnsafeSnapshotLink $root) { return }
    Get-ChildItem -LiteralPath $desktopNbaRepo -Directory -Filter "NBA_Pipeline_Run_*" -ErrorAction SilentlyContinue |
        ForEach-Object {
            if ([IO.Path]::GetFullPath($_.FullName) -eq $currentRun) { return }
            if ($_.Parent.FullName -ne $root.FullName -or (Test-UnsafeSnapshotLink $_)) { return }
            if ($_.Name -notmatch '^NBA_Pipeline_Run_(\d{4}-\d{2}-\d{2})_(?:[01]\d|2[0-3])[0-5]\d[0-5]\dET(?:_.+)?$') { return }
            $dateText = $Matches[1]
            $runDate = [datetime]::MinValue
            if (-not [datetime]::TryParseExact($dateText, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture,
                    [Globalization.DateTimeStyles]::None, [ref]$runDate)) { return }
            if ($runDate -lt $cutoffDate) {
                $candidate = $_
                try {
                    $manifest = Join-Path $candidate.FullName 'summary.json'
                    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) {
                        # Never recursively remove a directory without a matching receipt.
                        if ($candidate.GetFileSystemInfos().Count -gt 0) { return }
                        $candidate.Delete($false)
                        Write-Output "  [retention] removed $($candidate.Name)"
                        return
                    }
                    if (Test-UnsafeSnapshotLink (Get-Item -LiteralPath $manifest)) { return }
                    $receipt = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
                    if ($receipt.folder -isnot [string] -or $receipt.date -isnot [string]) { return }
                    if ($receipt.folder -cne $candidate.Name -or $receipt.date -cne $dateText) { return }
                    if (-not (Test-SnapshotTree $candidate)) { return }
                    Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction Stop
                    Write-Output "  [retention] removed $($_.Name)"
                } catch {
                    Write-Warning "Retention skipped $($candidate.FullName): $_"
                }
            }
        }
}
