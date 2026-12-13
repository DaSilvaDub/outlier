param(
    [string]$Date = "",
    [switch]$SharedLedger
)

$ErrorActionPreference = "Stop"

# Automatic post-matchup NBA settlement + shadow-lean audit. No reasoning-model calls.
$repoRoot = Split-Path -Parent $PSScriptRoot
$dataDir = if ($env:OUTLIER_NBA_DATA_DIR) { $env:OUTLIER_NBA_DATA_DIR } else { Join-Path $env:USERPROFILE 'outlier_nba_data' }
$storePath = Join-Path $dataDir "store\nba_games.sqlite3"
$reportsDir = Join-Path $dataDir "reports"
$ledger = Join-Path $dataDir "ledger\feedback.sqlite3"
$localRoot = Join-Path $env:LOCALAPPDATA "Outlier"
$logDir = Join-Path $localRoot "logs"
$logPath = Join-Path $logDir ("nba_postgame_matchup_{0}.log" -f (Get-Date -Format "yyyy-MM"))

New-Item -ItemType Directory -Path $logDir -Force | Out-Null

if (-not $Date) {
    $tz = [System.TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
    $Date = [System.TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $tz).ToString("yyyy-MM-dd")
}

$python = (Get-Command python -ErrorAction Stop).Source
Set-Location -LiteralPath $repoRoot

function Invoke-Logged {
    param([string]$Label, [string[]]$PyArgs, [int]$Retries = 1)
    for ($attempt = 1; $attempt -le $Retries; $attempt++) {
        $ErrorActionPreference = "Continue"
        $out = & $python @PyArgs 2>&1 | ForEach-Object { "$_" }
        $code = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        Add-Content -LiteralPath $logPath -Encoding UTF8 -Value @(
            "=== $(Get-Date -Format o) [$Label attempt=$attempt] exit=$code ==="
            $out
        )
        if ($code -eq 0) {
            return $out
        }
        if ($attempt -lt $Retries) {
            Start-Sleep -Seconds 5
        }
    }
    throw "$Label failed with exit code $code"
}

# 1. Settle finished tips in the ledger (log warning if Capture holds sqlite lock, never block audit)
$settleArgs = @("-m", "outlier_nba.cli", "settle")
if (-not $SharedLedger) { $settleArgs += @("--db", $ledger) }
try {
    Invoke-Logged -Label "settle" -PyArgs $settleArgs -Retries 3 | Out-Null
}
catch {
    Add-Content -LiteralPath $logPath -Encoding UTF8 -Value "=== $(Get-Date -Format o) [settle] skipped due to lock/error: $_ ==="
}

# 2. Audit today's NBA_Master_Report shadow leans against live ESPN finals + store
$auditOut = Invoke-Logged -Label "audit" -PyArgs @(
    "scripts\audit_nba_slate_leans.py",
    "--date", $Date,
    "--reports-dir", $reportsDir,
    "--store", $storePath
)
$auditOut | Select-Object -Last 1
