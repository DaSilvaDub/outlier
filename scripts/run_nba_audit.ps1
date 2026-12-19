# NBA Nightly Postgame Audit & Settlement Runner
param(
    [string]$Date = ""
)

$ErrorActionPreference = "Stop"
$outlierRepo = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }
$nbaPipelineRepo = "C:\Users\dasil\Dev\GitHub\nba-props-pipeline"
$python = "C:\Users\dasil\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

if (-not $Date) {
    $tz = [System.TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
    $nowEt = [System.TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $tz)
    $Date = $nowEt.AddDays(-1).ToString("yyyy-MM-dd")
}

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NBA Nightly Postgame Audit for $Date..."

    # Pre-Flight Storage Check (NBA-SYS-001)
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NBA-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting audit."
        exit 2
    }

    # The generator verifies pre-tip evidence and final boxes before writing a report.
    $reportAudit = Join-Path $outlierRepo "scripts\generate_scheduled_nba_audit.py"
    & $python $reportAudit --date $Date
    $reportAuditComplete = $LASTEXITCODE -eq 0

    # 1. Automated Scoreboard Health Verification (02:30 AM ET cron check)
    $healthCheckPy = Join-Path $outlierRepo "scripts\verify_espn_boxscore_health.py"
    if (Test-Path -LiteralPath $healthCheckPy) {
        Write-Output "[$(Get-Date -Format 'o')] Checking ESPN scoreboard & boxscore health..."
        & $python $healthCheckPy --date $Date
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "ESPN scoreboard health check failed; continuing with available local records."
        }
    }

    # Native commands (python.exe) do not trip $ErrorActionPreference = "Stop" in
    # Windows PowerShell 5.1, so every call below checks $LASTEXITCODE explicitly.

    # 2. Settle shadow ledger against boxscores. Delegate to run_nba_shadow.ps1 so
    # settle grades the same ledger capture writes to (the local trial ledger by
    # default; the shared ledger only with its explicit -SharedLedger switch) and
    # records nba_settle_status.json. A bare `outlier_nba.cli settle` defaults to
    # paths.FEEDBACK_DB_PATH and would skip the captured trial rows.
    Set-Location -LiteralPath $outlierRepo
    Write-Output "[$(Get-Date -Format 'o')] Settling outlier_nba shadow ledger..."
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $outlierRepo "scripts\run_nba_shadow.ps1") -Mode settle
    if ($LASTEXITCODE -ne 0) { throw "run_nba_shadow.ps1 -Mode settle failed with exit code $LASTEXITCODE" }

    # 3. Ingest historical box scores in nba-props-pipeline if script exists
    $fetchBoxPy = Join-Path $nbaPipelineRepo "scripts\fetch_historical_boxscores.py"
    if (Test-Path -LiteralPath $fetchBoxPy) {
        Write-Output "[$(Get-Date -Format 'o')] Ingesting historical boxscores..."
        & $python $fetchBoxPy --date $Date
        if ($LASTEXITCODE -ne 0) { throw "fetch_historical_boxscores.py failed with exit code $LASTEXITCODE" }
    }

    # A verified report receipt establishes provenance only. Applying rules also
    # requires a completed audit and historical validation. The legacy updater
    # extracts narrative notes and does not enforce either condition.

    # 5. Organize Desktop Today Audits folder. This is last-mile staging: the report, settle
    # and box-score ingest above are already done, so a failure here (for example an
    # unavailable OneDrive file) is a warning with its own exit code (4), not a failed audit.
    Write-Output "[$(Get-Date -Format 'o')] Organizing Desktop Today for NBA..."
    $organizerPy = Join-Path $outlierRepo "scripts\organize_desktop_today.py"
    $organizerFailed = $false
    if (Test-Path -LiteralPath $organizerPy) {
        & $python $organizerPy --sport NBA --date $Date --skip-drive
        if ($LASTEXITCODE -ne 0) {
            $organizerFailed = $true
            Write-Warning "organize_desktop_today.py failed with exit code $LASTEXITCODE; audit, settle and box scores completed but Desktop Today was not refreshed."
        }
    }

    if (-not $reportAuditComplete) {
        Write-Warning "NBA research maintenance finished for $Date. Scheduled report audit incomplete."
        exit 3
    }
    if ($organizerFailed) {
        exit 4
    }
    Write-Output "[$(Get-Date -Format 'o')] NBA report audit and research maintenance finished for $Date."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NBA Nightly Postgame Audit failed: $_"
    exit 1
}
