<#
.SYNOPSIS
  One NBA shadow day: refresh ratings, capture the market, price it with the team model, settle prior nights.

.DESCRIPTION
  ratings -> settle -> apply promotion evidence -> capture -> run, against a dedicated local ledger (default
  <DataDir>\ledger\feedback.sqlite3), NOT the shared calibration ledger: that file is large, sits behind
  a sync filter and has corrupted before. Everything is SHADOW (units 0). Nothing here sizes a bet and no
  reasoning model is called.

  -CaptureOnly takes just a market snapshot (capture) and settles prior nights. Closing-line value needs a
  snapshot within 60 minutes before each game's tip, and the full pass runs once a day, hours earlier, so no
  close can be verified from it alone. Schedule -CaptureOnly through the evening game window (for example every
  30 minutes) to give each game a verified close. It does not refit or reprice anything.

  Outlier login: run from a checkout that has config\.outlier_session, or pass -SessionDir (the canonical
  checkout's config\.outlier_session). With -SessionDir and no session folder in this checkout, a directory
  junction is created for the duration of the run and removed afterwards (never the target); the
  credentials are not read or copied.

  Run bundles are kept under <DataDir>\bundles (see outlier_nba/data_dirs.py), not in %TEMP%.

  First time on a machine: build the history once with `python -m outlier_nba.cli backfill --stage all`
  (or copy the store and ESPN cache) and keep it under <DataDir>.
#>
[CmdletBinding()]
param(
  [string]$DataDir = $(if ($env:OUTLIER_NBA_DATA_DIR) { $env:OUTLIER_NBA_DATA_DIR } else { Join-Path $env:USERPROFILE 'outlier_nba_data' }),
  [string]$Ledger = '',
  [string]$SessionDir = '',
  [string]$Date = '',
  [int]$Draws = 20000,
  [switch]$CaptureOnly
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$python = "C:\Users\dasil\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path -LiteralPath $python)) { $python = "python" }
Set-Location $repo
if (-not $Ledger) { $Ledger = Join-Path $DataDir 'ledger\feedback.sqlite3' }
$store = Join-Path $DataDir 'store\nba_games.sqlite3'
$env:OUTLIER_NBA_CACHE = Join-Path $DataDir 'cache'
# Run bundles (team_shadow.csv + sealed manifest.json) are the only record of each model row's market id
# and side, so they must outlive %TEMP%. The CLI resolves their location (outlier_nba/data_dirs.py:
# <DataDir>\bundles\{team,capture}, or OUTLIER_NBA_BUNDLES_DIR); this script leaves the bundle root to the CLI default.
$env:OUTLIER_NBA_DATA_DIR = $DataDir
New-Item -ItemType Directory -Force -Path (Split-Path $Ledger) | Out-Null
if (-not (Test-Path $store)) { throw "No games store at $store. Build it: python -m outlier_nba.cli backfill --stage all --store $store" }

$link = Join-Path $repo 'config\.outlier_session'
$madeLink = $false
if (-not (Test-Path $link) -and $SessionDir) {
  New-Item -ItemType Junction -Path $link -Target $SessionDir | Out-Null
  $madeLink = $true
}

function Invoke-Step([string]$Name, [string[]]$CliArgs) {
  Write-Host "== $Name"
  # Windows PowerShell 5.1 wraps redirected native stderr as ErrorRecords.
  $null = Get-Command $python -ErrorAction Stop
  $previousPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = 'Continue'
    $out = @(& $python -m outlier_nba.cli @CliArgs 2>&1)
    $code = $LASTEXITCODE
  } finally { $ErrorActionPreference = $previousPreference }
  if ($code -ne 0) {
    $detail = ($out | Select-Object -Last 8) -join [Environment]::NewLine
    throw "$Name failed (exit $code): $detail"
  }
  $last = $out | Where-Object { $_ -is [string] } | Select-Object -Last 1
  try {
    $j = $last | ConvertFrom-Json
    if ($j.run_id) {
      Write-Host ("   run {0} status={1} published={2}" -f $j.run_id, $j.status, $j.published)
      foreach ($r in $j.receipts) { Write-Host ("   {0,-20} {1,-10} received={2} {3}" -f $r.name, $r.status, $r.received, $r.reason) }
    } else { Write-Host "   $last" }
  } catch { Write-Host "   $last" }
}

try {
  if (-not $CaptureOnly) {
    $ratings = @('ratings', '--store', $store)
    if ($Date) { $ratings += @('--date', $Date) }
    Invoke-Step 'ratings (refresh results, fit as of today)' $ratings
  }
  Invoke-Step 'settle (prior nights)' @('settle', '--db', $Ledger)
  if (-not $CaptureOnly) {
    # Keep machine-specific evidence outside the checkout. Start with a fresh
    # template each day, so a missing ledger cannot carry yesterday's approval.
    $promotionFile = Join-Path (Split-Path -Parent $Ledger) 'nba_promotion.json'
    $env:OUTLIER_NBA_PROMOTION_FILE = $promotionFile
    Copy-Item -LiteralPath (Join-Path $repo 'config\nba_promotion.json') -Destination $promotionFile -Force
    Invoke-Step 'evaluate and apply settled evidence' @('promote', '--db', $Ledger, '--config', $promotionFile, '--apply')
  }
  Invoke-Step 'capture (market snapshots into the ledger)' @('capture', '--db', $Ledger)
  if (-not $CaptureOnly) {
    # Best-effort CTG player/onoff/lineup refresh for today's slate teams so player_model uses ctg_ridge
    # and ctg_onoff models fresh injuries (preventing F10 blocks).
    $ctgScript = Join-Path (Split-Path -Parent $repo) 'nba-props-pipeline\scrapers\cleaning_the_glass\Cleaning_Glass_Multi.py'
    $ctgStatusPath = Join-Path $DataDir 'ctg_cookie_status.json'
    if (Test-Path -LiteralPath $ctgScript) {
      $ctgOk = $true
      $ctgMsg = 'ok'
      try {
        $slateDay = if ($Date) { $Date } else { (Get-Date).ToString('yyyy-MM-dd') }
        $teamJson = & $python -c "import sys; from outlier_nba.ingest import espn_slate; b=espn_slate.fetch_scoreboard('$slateDay'); gs,_=espn_slate.parse_slate(b); print(','.join(sorted({t for g in gs for t in (g.away, g.home)})))" 2>$null
        $teams = @($teamJson -split ',' | Where-Object { $_ })
        $useAutoLogin = $false
        for ($i = 0; $i -lt $teams.Count; $i += 2) {
          $pair = ($teams[$i..([Math]::Min($i + 1, $teams.Count - 1))] -join ',')
          Write-Host "== ctg player refresh ($pair)"
          $previousPref = $ErrorActionPreference
          try {
            $ErrorActionPreference = 'Continue'
            $ctgArgs = @($ctgScript, $pair, '--pages', 'players,onoff,lineups', '--without-opponents', '--headless')
            if (-not $useAutoLogin) { $ctgArgs += '--cookies-only' }
            & $python @ctgArgs 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0 -and -not $useAutoLogin) {
              Write-Warning "CTG cookies stale/failed (exit $LASTEXITCODE) for $pair; retrying with automatic .env login..."
              $useAutoLogin = $true
              & $python $ctgScript $pair --pages players,onoff,lineups --without-opponents --headless 2>&1 | Out-Null
            }
            if ($LASTEXITCODE -ne 0) {
              $ctgOk = $false
              $ctgMsg = "CTG player refresh failed (exit $LASTEXITCODE) for $pair. Run ctg_manual_login.py."
              Write-Warning $ctgMsg
              break
            }
          } finally { $ErrorActionPreference = $previousPref }
        }
      } catch {
        $ctgOk = $false
        $ctgMsg = "CTG player refresh error: $_"
        Write-Warning $ctgMsg
      }
      $statusObj = @{ status = $(if ($ctgOk) { 'ok' } else { 'stale' }); checked_utc = (Get-Date).ToUniversalTime().ToString('o'); message = $ctgMsg }
      $statusObj | ConvertTo-Json | Set-Content -LiteralPath $ctgStatusPath -Encoding utf8
      if (-not $ctgOk) {
        try {
          [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
          $xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
          $nodes = $xml.GetElementsByTagName('text')
          $nodes[0].AppendChild($xml.CreateTextNode('Outlier NBA: CTG Cookies Stale')) | Out-Null
          $nodes[1].AppendChild($xml.CreateTextNode('CTG player/on-off refresh failed (F10 may block game lines). Run ctg_manual_login.py.')) | Out-Null
          $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
          [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('OutlierNBA').Show($toast)
        } catch {}
      }
    }
    $run = @('run', '--db', $Ledger, '--store', $store, '--draws', $Draws)
    if ($Date) { $run += @('--date', $Date) }
    Invoke-Step 'run (price the slate, record model probabilities)' $run
  }
} finally {
  if ($madeLink) { [System.IO.Directory]::Delete($link) }   # removes the junction only, never the target
}
Write-Host "done. ledger: $Ledger"
