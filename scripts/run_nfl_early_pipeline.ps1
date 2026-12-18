<#
.SYNOPSIS
  NFL Advance Slate Lookahead: early opening lines & provisional cards.

.DESCRIPTION
  Scheduled daily at 07:45 PM ET (Sports_NFL_Early_Pipeline_1945).
  Looks ahead from tomorrow through +7 days for the next NFL game window,
  runs the pipeline in advance mode (no tape refresh, no game scripts),
  exports a provisional nfl_only.csv, and stages locally on Desktop.

  This does NOT publish to Drive - it is a provisional advance lookahead.
  The morning master run (run_nfl_full_pipeline.ps1) handles Drive publication.

.PARAMETER Date
  Override the target date YYYY-MM-DD (default: auto-detected next game window).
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
    # NFL games are Thu/Sun/Mon. Look ahead from tomorrow through +7 days
    # for the next game day (Thursday=4, Sunday=0, Monday=1).
    $nowEt = Get-EasternNow
    for ($i = 1; $i -le 7; $i++) {
        $candidate = $nowEt.AddDays($i)
        $dow = [int]$candidate.DayOfWeek
        # Sunday=0, Monday=1, Thursday=4
        if ($dow -eq 0 -or $dow -eq 1 -or $dow -eq 4) {
            return $candidate.ToString("yyyy-MM-dd")
        }
    }
    # Fallback: tomorrow
    return $nowEt.AddDays(1).ToString("yyyy-MM-dd")
}

function Invoke-CheckedPython {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    & $python @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "python $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

if (-not $Date) { $Date = Get-NextNflGameDate }

try {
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
    Write-Output "[$(Get-Date -Format 'o')] Step 1: Running outlier_nfl.pipeline --date $Date (advance mode)..."
    & $python -m outlier_nfl.pipeline --date $Date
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
