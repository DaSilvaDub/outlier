<#
.SYNOPSIS
  NBA Pre-Lock T-20m Refresh (18:40 ET): catch 18:30-18:40 ET official scratches & closing lines.

.DESCRIPTION
  Scheduled daily at 06:40 PM ET (Outlier NBA PreLock 1840), 20 minutes before
  19:00 ET tipoffs. Re-runs `outlier_nba.cli slate` into `outlier_nba_data\reports`
  (updating the top-level nba_master_<date>_*.json used by postgame audits) and
  re-publishes `generate_scheduled_pregame.py` to Desktop\Today and Drive\today.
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
if (-not (Test-Path -LiteralPath $python)) { $python = "python" }

$DataDir = if ($env:OUTLIER_NBA_DATA_DIR) { $env:OUTLIER_NBA_DATA_DIR } else { Join-Path $env:USERPROFILE 'outlier_nba_data' }
$env:OUTLIER_NBA_DATA_DIR = $DataDir
$env:OUTLIER_NBA_CACHE = Join-Path $DataDir 'cache'

if (-not $Date) {
    try {
        $tz = [TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
        $Date = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $tz).ToString("yyyy-MM-dd")
    }
    catch {
        $Date = (Get-Date).ToString("yyyy-MM-dd")
    }
}

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NBA Pre-Lock Refresh (T-20m) for $Date..."

    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    if ($freeGb -lt 5.0) {
        Write-Error "[NBA-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB). Aborting."
        exit 2
    }

    Set-Location -LiteralPath $outlierRepo

    # 1. Refresh top-level outlier_nba_data\reports\nba_master_<date>_*.json with live lines & late scratches
    Write-Output "[$(Get-Date -Format 'o')] Running outlier_nba.cli slate --date $Date --no-refresh..."
    & $python -m outlier_nba.cli slate --date $Date --draws $Draws --no-refresh
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "outlier_nba.cli slate exited with code $LASTEXITCODE"
    }

    # 2. Re-publish scheduled pregame report bundle to Desktop\Today and Drive\today
    $pregame = Join-Path $env:USERPROFILE ".gemini\config\skills\nba-master-betting-pipeline\scripts\generate_scheduled_pregame.py"
    if (Test-Path -LiteralPath $pregame) {
        Write-Output "[$(Get-Date -Format 'o')] Re-publishing scheduled pregame bundle for $Date..."
        $pregameArgs = @($pregame, "--date", $Date, "--draws", $Draws)
        if ($SkipDrive) { $pregameArgs += "--skip-drive" }
        & $python @pregameArgs
        if ($LASTEXITCODE -ne 0) {
            throw "generate_scheduled_pregame.py failed with exit code $LASTEXITCODE"
        }
    }

    Write-Output "[$(Get-Date -Format 'o')] NBA Pre-Lock Refresh completed for $Date."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NBA Pre-Lock Refresh failed: $_"
    exit 1
}
