# NFL Nightly Postgame Audit & Settlement Runner
param(
    [string]$Date = "",
    [switch]$SpawnAntigravityChat
)

$ErrorActionPreference = "Stop"
$outlierRepo = if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } else { Split-Path -Parent $PSScriptRoot }
# Scheduled runs publish NFL reports to an untracked folder so they never dirty the canonical checkout.
if (-not $env:OUTLIER_NFL_REPORTS_DIR) { $env:OUTLIER_NFL_REPORTS_DIR = Join-Path $outlierRepo "reports\NFL_generated" }
$python = "C:\Users\dasil\AppData\Local\Programs\Python\Python313\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

if (-not $Date) {
    try {
        $tz = [System.TimeZoneInfo]::FindSystemTimeZoneById("Eastern Standard Time")
        $nowEt = [System.TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $tz)
        if ($nowEt.Hour -lt 12) {
            $Date = $nowEt.AddDays(-1).ToString("yyyy-MM-dd")
        } else {
            $Date = $nowEt.ToString("yyyy-MM-dd")
        }
    }
    catch {
        $Date = (Get-Date).ToString("yyyy-MM-dd")
    }
}

try {
    Write-Output "[$(Get-Date -Format 'o')] Starting NFL Nightly Postgame Audit for $Date..."

    # Pre-Flight Storage Check
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NFL-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting audit."
        exit 2
    }

    Set-Location -LiteralPath $outlierRepo

    # 1. Update NFL signal scorecard & performance ledger
    $scorecardPy = Join-Path $outlierRepo "scripts\nfl_signal_scorecard.py"
    if (Test-Path $scorecardPy) {
        Write-Output "[$(Get-Date -Format 'o')] Running NFL signal scorecard & bet grading..."
        & $python $scorecardPy --date $Date
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "nfl_signal_scorecard.py exited with code $LASTEXITCODE; continuing audit..."
        }
    }

    # 2. Auto-correct and hardwire audit rules into outlier config & SKILL.md
    $autoCorrectPy = Join-Path $outlierRepo "scripts\auto_correct_audit.py"
    if (Test-Path $autoCorrectPy) {
        Write-Output "[$(Get-Date -Format 'o')] Executing auto-correction and audit upgrades for NFL..."
        & $python $autoCorrectPy --sport NFL --date $Date
        if ($LASTEXITCODE -ne 0) { throw "auto_correct_audit.py failed with exit code $LASTEXITCODE" }
    }

    # 3. Organize Desktop Today Audits folder
    Write-Output "[$(Get-Date -Format 'o')] Organizing Desktop Today for NFL..."
    $organizerPy = Join-Path $outlierRepo "scripts\organize_desktop_today.py"
    if (Test-Path -LiteralPath $organizerPy) {
        & $python $organizerPy --sport NFL --date $Date --skip-drive
        if ($LASTEXITCODE -ne 0) { throw "organize_desktop_today.py failed with exit code $LASTEXITCODE" }
    }

    # 4. Optional Antigravity chat notification / report display
    if ($SpawnAntigravityChat -or $env:SPAWN_ANTIGRAVITY_CHAT -eq "1") {
        $agentApi = "C:\Users\dasil\.gemini\antigravity\bin\agentapi.bat"
        if (Test-Path $agentApi) {
            Write-Output "[$(Get-Date -Format 'o')] Spawning Antigravity chat for NFL Postgame Audit..."
            $chatPrompt = "The automated NFL Postgame Audit has completed for $Date and auto-corrected model directives.`n`nPlease read the latest audit in $env:OUTLIER_NFL_REPORTS_DIR (falling back to reports/NFL for older slates) and present the Scorecard, Playbook updates, and Hardwired Directives summary directly in this chat."
            & $agentApi new-conversation --title="NFL Postgame Audit & Auto-Correction - $Date" -- $chatPrompt
        }
    }

    Write-Output "[$(Get-Date -Format 'o')] NFL Nightly Postgame Audit completed successfully for $Date."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NFL Nightly Postgame Audit failed: $_"
    exit 1
}
