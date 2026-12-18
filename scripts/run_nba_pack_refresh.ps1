# NBA Daily Pack Refresh Runner
param(
    [string]$Date = "",
    [switch]$SkipDrive
)

$ErrorActionPreference = "Stop"
$outlierRepo = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NBA Daily Pack Refresh..."
    $refreshScript = Join-Path $outlierRepo "scripts\refresh_nba_pack.ps1"
    $refreshArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $refreshScript)
    if ($Date) { $refreshArgs += @("-Date", $Date) }
    if ($SkipDrive) { $refreshArgs += @("-SkipDrive") }

    & powershell.exe @refreshArgs
    if ($LASTEXITCODE -ne 0) { throw "refresh_nba_pack.ps1 failed with exit code $LASTEXITCODE" }

    Write-Output "[$(Get-Date -Format 'o')] NBA Daily Pack Refresh completed successfully."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NBA Daily Pack Refresh failed: $_"
    exit 1
}
