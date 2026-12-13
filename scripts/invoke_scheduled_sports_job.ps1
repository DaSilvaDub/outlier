[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet(
        "run_nba_audit", "run_nba_early_pipeline", "run_nba_full_pipeline", "run_nba_pack_refresh",
        "run_ncaa_audit", "run_ncaa_early_pipeline", "run_ncaa_full_pipeline", "run_ncaa_pack_refresh",
        "run_nfl_audit", "run_nfl_early_pipeline", "run_nfl_full_pipeline", "run_nfl_pack_refresh",
        "sync_all_sports_to_drive"
    )]
    [string]$Job,
    [Parameter(Mandatory = $true)]
    [ValidatePattern("^[a-zA-Z0-9_ -]+$")]
    [string]$TaskName,
    [string]$RepoRoot = "C:\Users\dasil\Dev\GitHub\outlier"
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "publication_guards.ps1")
$env:OUTLIER_SCHEDULED_REPO_ROOT = $RepoRoot
$env:OUTLIER_SCHEDULED_DESKTOP = Join-Path $env:USERPROFILE "Desktop"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUNBUFFERED = "1"

$logDir = Join-Path $env:LOCALAPPDATA "Outlier\scheduler\$TaskName"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$start = [DateTime]::UtcNow
$runId = $start.ToString("yyyyMMddTHHmmssfffZ") + "-$PID"
$metadata = Join-Path $logDir "$runId.status.json"
$stdout = Join-Path $logDir "$runId.out.log"
$stderr = Join-Path $logDir "$runId.err.log"
$status = [ordered]@{ job = $Job; task = $TaskName; started_utc = $start.ToString("o"); state = "running" }
$status | ConvertTo-Json | Set-Content -LiteralPath $metadata -Encoding UTF8

$exitCode = 1
$lock = $null
$ownsLock = $false
try {
    $entry = Join-Path $PSScriptRoot "$Job.ps1"
    Assert-RequiredFile $entry
    $commandArguments = @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ('"{0}"' -f $entry))
    if ($Job -match '^run_(nba|nfl|ncaa)_') {
        $sport = $Matches[1].ToUpperInvariant()
        $lock = New-ScheduledSportMutex -RepoRoot $RepoRoot -Sport $sport
        try { $ownsLock = $lock.WaitOne([TimeSpan]::FromMinutes(10)) }
        catch [Threading.AbandonedMutexException] { $ownsLock = $true }
        if (-not $ownsLock) { throw "A previous $sport job still owns the scheduler lock." }
        if ($Job -match '_(full_pipeline|pack_refresh)$' -and (Test-ScheduledPublicationHold -RepoRoot $RepoRoot -Sport $sport)) {
            $commandArguments += "-SkipDrive"
            $status["publication"] = "held"
        }
    }

    $runner = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $process = Start-Process -FilePath $runner -ArgumentList $commandArguments -WorkingDirectory $RepoRoot -RedirectStandardOutput $stdout -RedirectStandardError $stderr -WindowStyle Hidden -Wait -PassThru
    $exitCode = $process.ExitCode
    $status["state"] = switch ($exitCode) {
        0 { "completed" }
        3 { "incomplete" }
        default { "failed" }
    }
}
catch {
    $status["state"] = "failed"
    $status["error"] = $_.Exception.Message
    [Console]::Error.WriteLine($_.Exception.Message)
}
finally {
    if ($ownsLock) { $lock.ReleaseMutex() }
    if ($null -ne $lock) { $lock.Dispose() }
    $status["exit_code"] = $exitCode
    $status["finished_utc"] = [DateTime]::UtcNow.ToString("o")
    $status | ConvertTo-Json | Set-Content -LiteralPath $metadata -Encoding UTF8
}
exit $exitCode
