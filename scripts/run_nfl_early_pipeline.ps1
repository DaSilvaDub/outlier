<#
.SYNOPSIS
  NFL Advance Slate Lookahead: early opening lines & provisional cards.

.DESCRIPTION
  Scheduled daily at 07:45 PM ET (Sports_NFL_Early_Pipeline_1945).
  Picks the next date that has an NFL game on the Outlier schedule (any weekday),
  runs the pipeline in advance mode (no tape refresh, no game scripts, no *_latest),
  exports a provisional nfl_only.csv, and stages locally on Desktop.

  This does NOT publish to Drive - it is a provisional advance lookahead.
  The morning master run (run_nfl_full_pipeline.ps1) handles Drive publication.

.PARAMETER Date
  Override the target date YYYY-MM-DD (default: next date on the schedule with a game).
#>
[CmdletBinding()]
param(
    [string]$Date = ""
)

$ErrorActionPreference = "Stop"
$outlierRepo = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }
# Scheduled runs publish NFL reports to an untracked folder so they never dirty the canonical checkout.
if (-not $env:OUTLIER_NFL_REPORTS_DIR) { $env:OUTLIER_NFL_REPORTS_DIR = Join-Path $outlierRepo "reports\NFL_generated" }
$python = "C:\Users\dasil\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

function Get-EasternNow {
    try {
        $tz = [TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
        return [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $tz)
    }
    catch {
        return (Get-Date)
    }
}

function Get-NextNflGameDate {
    # Next slate is whichever later date the schedule has a game on.
    $today = (Get-EasternNow).ToString("yyyy-MM-dd")
    $code = @'
from datetime import date
import sys
from outlier_nfl.api import OutlierNflApiClient
from outlier_nfl.weekly import next_game_date

found = next_game_date(
    OutlierNflApiClient().fetch_schedule()['events'],
    date.fromisoformat(sys.argv[1]),
)
if not found:
    sys.exit('no NFL game after ' + sys.argv[1])
print(found)
'@
    Push-Location -LiteralPath $outlierRepo
    try {
        $found = & $python -c $code $today
    }
    finally {
        Pop-Location
    }
    if ($LASTEXITCODE -ne 0) {
        throw "next NFL game date lookup failed"
    }
    return ($found | Out-String).Trim()
}

function Invoke-CheckedPython {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    & $python @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "python $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

try {
    if (-not $Date) { $Date = Get-NextNflGameDate }

    Write-Output "[$(Get-Date -Format 'o')] Starting NFL Early Pipeline (advance lookahead) for $Date..."

    # Pre-Flight Storage Check
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NFL-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting pipeline."
        exit 2
    }

    Set-Location -LiteralPath $outlierRepo

    # Step 1: Run NFL pipeline in advance mode (no --refresh-tape, no --generate-game-script)
    Write-Output "[$(Get-Date -Format 'o')] Step 1: Running outlier_nfl.pipeline --date $Date --no-write-latest (advance mode)..."
    & $python -m outlier_nfl.pipeline --date $Date --no-write-latest
    if ($LASTEXITCODE -ne 0) { throw "outlier_nfl.pipeline failed with exit code $LASTEXITCODE" }

    # Step 2: Export provisional nfl_only.csv
    $exportCsv = Join-Path $outlierRepo "data\NFL\exports\nfl_only_advance_$Date.csv"
    $exportDir = Split-Path -Parent $exportCsv
    New-Item -ItemType Directory -Path $exportDir -Force | Out-Null
    Write-Output "[$(Get-Date -Format 'o')] Step 2: Exporting provisional nfl_only.csv..."
    Invoke-CheckedPython @("scripts\export_nfl_extra_pack.py", "--date", $Date, "--out", $exportCsv)

    # Step 3: Organize Desktop locally (no Drive)
    $organizerPy = Join-Path $outlierRepo "scripts\organize_desktop_today.py"
    if (Test-Path -LiteralPath $organizerPy) {
        Write-Output "[$(Get-Date -Format 'o')] Step 3: Organizing Desktop Today for NFL (local only)..."
        Invoke-CheckedPython @($organizerPy, "--sport", "NFL", "--date", $Date, "--skip-drive")
    }

    Write-Output "[$(Get-Date -Format 'o')] NFL Early Pipeline completed successfully for $Date (advance/provisional - not published to Drive)."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NFL Early Pipeline failed: $_"
    exit 1
}
