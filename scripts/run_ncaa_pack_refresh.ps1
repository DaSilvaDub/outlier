# NCAA Daily Pack Refresh Runner
param(
    [string]$Date = "",
    [switch]$SkipDrive
)

$ErrorActionPreference = "Stop"
$outlierRepo = "C:\Users\dasil\Dev\GitHub\outlier"
. (Join-Path $PSScriptRoot "publication_guards.ps1")

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NCAA Daily Pack Refresh..."
    $refreshScript = Join-Path $PSScriptRoot "refresh_ncaa_pack.ps1"
    $refreshArgs = @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", $refreshScript)
    if ($Date) { $refreshArgs += @("-Date", $Date) }
    if ($SkipDrive -or (Test-ScheduledPublicationHold -RepoRoot $outlierRepo -Sport NCAA)) {
        Write-Output "[LOCAL ONLY] NCAA Drive publication skipped."
        $refreshArgs += "-SkipDrive"
    }

    & powershell.exe @refreshArgs
    if ($LASTEXITCODE -eq 4) {
        Write-Output "[$(Get-Date -Format 'o')] NCAA-NO-SLATE: no rows to publish for this slate; nothing staged or published. Not an error."
        exit 0
    }
    if ($LASTEXITCODE -ne 0) { throw "refresh_ncaa_pack.ps1 failed with exit code $LASTEXITCODE" }

    Write-Output "[$(Get-Date -Format 'o')] NCAA Daily Pack Refresh completed successfully."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NCAA Daily Pack Refresh failed: $_"
    exit 1
}
