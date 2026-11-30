<#
.SYNOPSIS
  NBA Next-Day Advance Lookahead: refresh tomorrow's ratings, price the slate, capture closing lines.

.DESCRIPTION
  Scheduled daily at 06:15 PM ET (Sports_NBA_Early_Pipeline_1815).
  Computes tomorrow's Eastern date, then runs:
    1. ratings --date tomorrow  (refresh results, fit model for tomorrow)
    2. slate --date tomorrow    (price tomorrow's slate with 50k MC sims)
    3. capture --only-if-due    (closing-line snapshot if games in progress)
    4. organize_desktop_today   (stage locally, no Drive publish)

  This is a provisional advance lookahead — it does NOT publish to Drive.

.PARAMETER Date
  Override the target date YYYY-MM-DD (default: tomorrow in America/New_York).

.PARAMETER Draws
  Monte Carlo simulation draws (default: 50000).
#>
[CmdletBinding()]
param(
    [string]$Date = "",
    [int]$Draws = 50000
)

$ErrorActionPreference = "Stop"
$outlierRepo = "C:\Users\dasil\Dev\GitHub\outlier"
$python = "C:\Users\dasil\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

$DataDir = if ($env:OUTLIER_NBA_DATA_DIR) { $env:OUTLIER_NBA_DATA_DIR } else { Join-Path $env:USERPROFILE 'outlier_nba_data' }
$store = Join-Path $DataDir 'store\nba_games.sqlite3'
$ledger = Join-Path $DataDir 'ledger\feedback.sqlite3'
$env:OUTLIER_NBA_DATA_DIR = $DataDir
$env:OUTLIER_NBA_CACHE = Join-Path $DataDir 'cache'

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

function Invoke-CheckedPython {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    & $python @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "python $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NBA Early Pipeline (advance lookahead) for $Date..."

    # Pre-Flight Storage Check (NBA-SYS-001)
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NBA-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting pipeline."
        exit 2
    }

    if (-not (Test-Path $store)) {
        throw "No games store at $store. Build it: python -m outlier_nba.cli backfill --stage all --store $store"
    }

    Set-Location -LiteralPath $outlierRepo

    # Step 1: Refresh results, fit model for tomorrow
    Write-Output "[$(Get-Date -Format 'o')] Step 1: ratings --date $Date..."
    Invoke-CheckedPython @("-m", "outlier_nba.cli", "ratings", "--date", $Date, "--store", $store)

    # Step 2: Price tomorrow's slate with MC sims
    Write-Output "[$(Get-Date -Format 'o')] Step 2: slate --date $Date --draws $Draws..."
    Invoke-CheckedPython @("-m", "outlier_nba.cli", "slate", "--date", $Date, "--draws", $Draws, "--store", $store)

    # Step 3: Capture closing-line snapshot if games in progress
    Write-Output "[$(Get-Date -Format 'o')] Step 3: capture --only-if-due..."
    Invoke-CheckedPython @("-m", "outlier_nba.cli", "capture", "--db", $ledger, "--only-if-due")

    # Step 4: Organize Desktop locally (no Drive)
    $organizerPy = Join-Path $outlierRepo "scripts\organize_desktop_today.py"
    if (Test-Path -LiteralPath $organizerPy) {
        Write-Output "[$(Get-Date -Format 'o')] Step 4: Organizing Desktop Today for NBA (local only)..."
        Invoke-CheckedPython @($organizerPy, "--sport", "NBA", "--date", $Date, "--skip-drive")
    }

    # Step 5: Snapshot all NBA data to Desktop\NBA REPO
    Write-Output "[$(Get-Date -Format 'o')] Step 5: Snapshotting NBA data to Desktop..."
    $snapshotScript = Join-Path $outlierRepo "scripts\snapshot_nba_repo.ps1"
    $snapshotArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $snapshotScript, "-Date", $Date, "-Label", "early")
    & powershell.exe @snapshotArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "snapshot_nba_repo.ps1 exited with code $LASTEXITCODE; pipeline data is still valid."
    }

    Write-Output "[$(Get-Date -Format 'o')] NBA Early Pipeline completed successfully for $Date (advance/provisional — not published to Drive)."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NBA Early Pipeline failed: $_"
    exit 1
}
