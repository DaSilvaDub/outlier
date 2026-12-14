param([switch]$Install)
$ErrorActionPreference = "Stop"

# NFL weekly refresh: price snapshots + traced best bets for every remaining game this week.
# Paid reasoning stays off (deterministic pipeline only).
#
# Schedule (times are the machine's local clock; set them for US Eastern):
#   Tue 10:00, Tue 18:00  opening baseline + first movement read (early-week provisional)
#   Thu 15:00             game-day refresh for Thursday Night Football
#   Sun 10:30             game-day refresh for all Sunday games
#   Mon 15:00             game-day refresh for Monday Night Football
# Only a game-day refresh can mark a pick VALIDATED.
#
# Install all five tasks once:
#   powershell -ExecutionPolicy Bypass -File scripts\run_nfl_weekly_snapshots.ps1 -Install

$repoRoot = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }
# Scheduled runs publish NFL reports to an untracked folder so they never dirty the canonical checkout.
if (-not $env:OUTLIER_NFL_REPORTS_DIR) { $env:OUTLIER_NFL_REPORTS_DIR = Join-Path $repoRoot "reports\NFL_generated" }
$alertsDir = Join-Path $repoRoot "calibration\alerts"
$statusPath = Join-Path $alertsDir "nfl_weekly_status.json"
$scriptPath = Join-Path $repoRoot "scripts\run_nfl_weekly_snapshots.ps1"

if ($Install) {
    $tasks = @(
        @{ Name = "Outlier NFL Weekly - Tue AM"; Day = "Tuesday";   Time = "10:00" },
        @{ Name = "Outlier NFL Weekly - Tue PM"; Day = "Tuesday";   Time = "18:00" },
        @{ Name = "Outlier NFL Weekly - Thu";    Day = "Thursday";  Time = "15:00" },
        @{ Name = "Outlier NFL Weekly - Sun";    Day = "Sunday";    Time = "10:30" },
        @{ Name = "Outlier NFL Weekly - Mon";    Day = "Monday";    Time = "15:00" }
    )
    # schtasks /Create defaults refuse to start on battery and never catch up a missed run,
    # which on a laptop left the Tue PM and Thu tasks without a single run. Register with
    # explicit settings instead: run on battery, catch up after sleep/shutdown, wait for the
    # network, and restart after a failed run (DNS is often not up right after wake).
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`"" `
        -WorkingDirectory $repoRoot
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -RunOnlyIfNetworkAvailable -MultipleInstances IgnoreNew `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 10) `
        -ExecutionTimeLimit (New-TimeSpan -Hours 3)
    $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
        -LogonType Interactive -RunLevel Limited
    foreach ($task in $tasks) {
        $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $task.Day -At $task.Time
        Register-ScheduledTask -TaskName $task.Name -Action $action -Trigger $trigger `
            -Settings $settings -Principal $principal -Force | Out-Null
        Write-Output "Registered: $($task.Name)"
    }
    Write-Output "Installed $($tasks.Count) NFL weekly tasks."
    return
}

function Write-WeeklyStatus {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("ok", "failed")][string]$Status,
        [Parameter(Mandatory = $true)][string]$Message
    )
    New-Item -ItemType Directory -Path $alertsDir -Force | Out-Null
    $payload = [ordered]@{
        status = $Status
        timestamp_utc = [DateTime]::UtcNow.ToString("o")
        message = $Message
    }
    $temporary = "$statusPath.tmp"
    $payload | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $temporary -Encoding UTF8
    Move-Item -LiteralPath $temporary -Destination $statusPath -Force
}

try {
    Set-Location -LiteralPath $repoRoot
    Write-Output "Running NFL weekly refresh (reasoning off)..."
    # The API client already retries for ~30s. A machine that just woke can have no DNS for
    # minutes (getaddrinfo 11001), so retry the whole run before reporting failure.
    $maxAttempts = 3
    for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
        & python -m outlier_nfl.weekly
        if ($LASTEXITCODE -eq 0) { break }
        if ($attempt -lt $maxAttempts) {
            Write-Warning "outlier_nfl.weekly exited $LASTEXITCODE (attempt $attempt/$maxAttempts); retrying in 120s."
            Start-Sleep -Seconds 120
        }
        else {
            throw "python -m outlier_nfl.weekly failed with exit code $LASTEXITCODE after $maxAttempts attempts"
        }
    }
    Write-WeeklyStatus -Status "ok" -Message "NFL weekly refresh completed."
}
catch {
    Write-WeeklyStatus -Status "failed" -Message $_.Exception.Message
    throw
}
