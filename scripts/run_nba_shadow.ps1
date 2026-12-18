param(
    [Parameter(Mandatory = $true)][ValidateSet("capture", "settle")][string]$Mode,
    # Write the shared feedback ledger instead of the daily model ledger. Leave off until
    # a trial settle has graded real box scores correctly.
    [switch]$SharedLedger
)

$ErrorActionPreference = "Stop"

# NBA shadow capture/settle for Task Scheduler. No reasoning-model calls.
#   capture: ticks every 15 min; `--only-if-due` skips unless a tip within 30 min lacks a
#            capture in its 60-min verified-close window (or the slate is >12h stale), so a
#            tick is cheap and a real capture (~2 min, ~175 MB) runs only when CLV needs it.
#   settle : once a morning, grades every unsettled tip that has already started.
# Run bundles live under %LOCALAPPDATA%\Outlier, off the cloud-filtered
# checkout (see calibration corruption history) and out of %TEMP% (wiped daily at 03:00).
# Install: scripts\install_nba_shadow_tasks.ps1

$repoRoot = Split-Path -Parent $PSScriptRoot
$localRoot = Join-Path $env:LOCALAPPDATA "Outlier"
$nbaDir = Join-Path $localRoot "NBA"
# Match nba_shadow_daily.ps1 so pre-tip quotes and decisions can be joined.
$dataDir = if ($env:OUTLIER_NBA_DATA_DIR) { $env:OUTLIER_NBA_DATA_DIR } else { Join-Path $env:USERPROFILE 'outlier_nba_data' }
$modelLedger = Join-Path $dataDir 'ledger\feedback.sqlite3'
if (-not $SharedLedger -and -not (Test-Path -LiteralPath $modelLedger -PathType Leaf)) {
    throw "NBA daily ledger missing: $modelLedger. Run the daily model before scheduled capture."
}
$logDir = Join-Path $localRoot "logs"
$statusPath = Join-Path $logDir "nba_${Mode}_status.json"
$logPath = Join-Path $logDir ("nba_shadow_{0}.log" -f (Get-Date -Format "yyyy-MM"))

New-Item -ItemType Directory -Path $nbaDir, $logDir -Force | Out-Null

function Write-Status {
    param([string]$Status, [int]$ExitCode, [string]$Summary)
    $payload = [ordered]@{
        mode = $Mode
        status = $Status
        exit_code = $ExitCode
        timestamp_utc = [DateTime]::UtcNow.ToString("o")
        ledger = $(if ($SharedLedger) { "shared" } else { $modelLedger })
        summary = $Summary
    }
    $temporary = "$statusPath.tmp"
    $payload | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $temporary -Encoding UTF8
    Move-Item -LiteralPath $temporary -Destination $statusPath -Force
}

$arguments = @("-m", "outlier_nba.cli", $Mode)
if (-not $SharedLedger) { $arguments += @("--db", $modelLedger) }
if ($Mode -eq "capture") { $arguments += @("--nba-dir", $nbaDir, "--only-if-due") }

$exitCode = 1
$summary = ""
try {
    Set-Location -LiteralPath $repoRoot
    $python = (Get-Command python -ErrorAction Stop).Source
    # The CLI prints one JSON line on stdout; structlog goes to stderr. Keep both.
    # Windows PowerShell 5.1 turns native stderr into terminating errors under "Stop".
    $ErrorActionPreference = "Continue"
    $output = & $python @arguments 2>&1 | ForEach-Object { "$_" }
    $exitCode = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    $summary = ($output | Where-Object { $_.StartsWith("{") } | Select-Object -Last 1)
    Add-Content -LiteralPath $logPath -Encoding UTF8 -Value @(
        "=== $(Get-Date -Format o) $Mode exit=$exitCode ==="
        $output
    )
}
catch {
    $summary = $_.Exception.Message
    Add-Content -LiteralPath $logPath -Encoding UTF8 -Value "=== $(Get-Date -Format o) $Mode error: $summary"
}

$status = if ($exitCode -ne 0) { "failed" } elseif ($summary -match '"skipped": true') { "skipped" } else { "ok" }
if ($status -eq "skipped") {
    # Keep the last real capture's status readable; a skip only bumps the heartbeat.
    Set-Content -LiteralPath (Join-Path $logDir "nba_capture_heartbeat.txt") -Encoding UTF8 `
        -Value "$([DateTime]::UtcNow.ToString('o')) $summary"
}
else {
    Write-Status -Status $status -ExitCode $exitCode -Summary $summary
}

if ($Mode -eq "capture") {
    $python = (Get-Command python -ErrorAction Stop).Source
    if ($status -eq "ok") {
        try {
            Set-Location -LiteralPath $repoRoot
            $ErrorActionPreference = "Continue"
            $slateOut = & $python -m outlier_nba.cli slate 2>&1 | ForEach-Object { "$_" }
            $slateExit = $LASTEXITCODE
            $ErrorActionPreference = "Stop"
            Add-Content -LiteralPath $logPath -Encoding UTF8 -Value @(
                "=== $(Get-Date -Format o) pre-tip slate exit=$slateExit ==="
                $slateOut
            )
        }
        catch {
            Add-Content -LiteralPath $logPath -Encoding UTF8 -Value "=== $(Get-Date -Format o) pre-tip slate error: $_"
        }
    }
    try {
        Set-Location -LiteralPath $repoRoot
        $ErrorActionPreference = "Continue"
        $watchOut = & $python -m outlier_nba.cli watch-injuries 2>&1 | ForEach-Object { "$_" }
        $watchExit = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        Add-Content -LiteralPath $logPath -Encoding UTF8 -Value @(
            "=== $(Get-Date -Format o) watch-injuries exit=$watchExit ==="
            $watchOut
        )
    }
    catch {
        Add-Content -LiteralPath $logPath -Encoding UTF8 -Value "=== $(Get-Date -Format o) watch-injuries error: $_"
    }
}
elseif ($Mode -eq "settle") {
    $python = (Get-Command python -ErrorAction Stop).Source
    # Last few days into the store the audits read. backfill --stage all walks the
    # whole season into data/NBA/store, which they do not.
    $store = Join-Path $dataDir 'store\nba_games.sqlite3'
    $cache = Join-Path $dataDir 'cache\espn_cache'
    $reports = Join-Path $dataDir 'reports'
    foreach ($step in @(
        @{ Name = "ratings"; Args = @(
            "-m", "outlier_nba.cli", "ratings",
            "--store", $store, "--cache-dir", $cache,
            "--out-dir", (Join-Path $dataDir 'model')
        ) },
        @{ Name = "bet-card-audit"; Args = @(
            "scripts\audit_nba_bet_card.py",
            "--store", $store, "--reports-dir", $reports, "--out-dir", $reports
        ) }
    )) {
        try {
            Set-Location -LiteralPath $repoRoot
            $ErrorActionPreference = "Continue"
            $stepOut = & $python @($step.Args) 2>&1 | ForEach-Object { "$_" }
            $stepExit = $LASTEXITCODE
            $ErrorActionPreference = "Stop"
            Add-Content -LiteralPath $logPath -Encoding UTF8 -Value @(
                "=== $(Get-Date -Format o) $($step.Name) exit=$stepExit ==="
                $stepOut
            )
        }
        catch {
            Add-Content -LiteralPath $logPath -Encoding UTF8 -Value "=== $(Get-Date -Format o) $($step.Name) error: $_"
        }
    }
}
exit $exitCode
