# NFL Daily Pack Refresh Runner
param(
    [string]$Date = "",
    [switch]$SkipDrive
)

$ErrorActionPreference = "Stop"
$outlierRepo = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }
# Scheduled runs publish NFL reports to an untracked folder so they never dirty the canonical checkout.
if (-not $env:OUTLIER_NFL_REPORTS_DIR) { $env:OUTLIER_NFL_REPORTS_DIR = Join-Path $outlierRepo "reports\NFL_generated" }
$python = "C:\Users\dasil\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NFL Daily Pack Refresh..."
    $refreshScript = Join-Path $outlierRepo "scripts\refresh_nfl_pack.ps1"
    $refreshArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $refreshScript)
    if ($Date) { $refreshArgs += @("-Date", $Date) }
    if ($SkipDrive) { $refreshArgs += @("-SkipDrive") }

    & powershell.exe @refreshArgs
    if ($LASTEXITCODE -eq 4) {
        Write-Output "[$(Get-Date -Format 'o')] NFL-NO-SLATE: no rows to publish for this slate; nothing staged. Not an error."
        exit 0
    }
    if ($LASTEXITCODE -ne 0) { throw "refresh_nfl_pack.ps1 failed with exit code $LASTEXITCODE" }

    # The refresh script already staged Desktop Today locally. This pass only stages
    # Fresh_Data to Drive, and the organizer refuses that (exit 3) while a publication
    # hold is active. -SkipDrive therefore has nothing left to do here.
    if (-not $SkipDrive) {
        Write-Output "[$(Get-Date -Format 'o')] Staging NFL Fresh_Data to Drive..."
        $organizerArgs = @((Join-Path $outlierRepo "scripts\organize_desktop_today.py"), "--sport", "NFL")
        if ($Date) { $organizerArgs += @("--date", $Date) }
        & $python @organizerArgs
        if ($LASTEXITCODE -ne 0) { throw "organize_desktop_today.py failed with exit code $LASTEXITCODE" }
    }

    Write-Output "[$(Get-Date -Format 'o')] NFL Daily Pack Refresh completed successfully."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NFL Daily Pack Refresh failed: $_"
    exit 1
}
