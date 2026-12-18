# NCAA Nightly Postgame Audit & Settlement Runner
param(
    [string]$Date = "",
    [switch]$SpawnAntigravityChat
)

$ErrorActionPreference = "Stop"
$outlierRepo = "C:\Users\dasil\Dev\GitHub\outlier"
$cfbRepo = "C:\Users\dasil\Dev\GitHub\cfb-analytics"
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
    Write-Output "[$(Get-Date -Format 'o')] Starting NCAA Nightly Postgame Audit for $Date..."

    # Pre-Flight Storage Check
    $freeGb = [math]::Round((Get-PSDrive C).Free / 1GB, 2)
    Write-Output "[$(Get-Date -Format 'o')] Host C: storage check: $freeGb GB free."
    if ($freeGb -lt 5.0) {
        Write-Error "[NCAA-SYS-001 VIOLATION] Host C: drive has only $freeGb GB free (< 5.0 GB minimum required). Aborting audit."
        exit 2
    }

    if (-not (Test-Path $cfbRepo)) {
        throw "cfb-analytics repo not found at $cfbRepo"
    }

    # 1. Daily scoring and settlement
    Push-Location $cfbRepo
    try {
        Write-Output "[$(Get-Date -Format 'o')] Ingesting completed CFB game scores and settling bets..."
        & $python -m cfb_analytics.cli daily --with-scoring
        & $python -m cfb_analytics.cli settle --date $Date

        # 2. Run postgame audit engine
        $auditScript = Join-Path $cfbRepo "scripts\run_nightly_audit.py"
        if (Test-Path $auditScript) {
            Write-Output "[$(Get-Date -Format 'o')] Generating 12-section NCAA nightly audit report..."
            & $python $auditScript --date $Date
        }
    }
    finally {
        Pop-Location
    }

    # 3. Auto-correct and hardwire audit rules into cfb-analytics & SKILL.md
    $autoCorrectPy = Join-Path $outlierRepo "scripts\auto_correct_audit.py"
    if (Test-Path $autoCorrectPy) {
        Write-Output "[$(Get-Date -Format 'o')] Executing auto-correction and audit upgrades for NCAA..."
        & $python $autoCorrectPy --sport NCAA --date $Date
        if ($LASTEXITCODE -ne 0) { throw "auto_correct_audit.py failed with exit code $LASTEXITCODE" }
    }

    # 3b. Mark logged reports for this slate as audited in analysis_audit_log.jsonl
    $auditLoggerPy = Join-Path $outlierRepo "scripts\analysis_audit_logger.py"
    if (Test-Path -LiteralPath $auditLoggerPy) {
        Write-Output "[$(Get-Date -Format 'o')] Auditing logged NCAA analysis reports for $Date..."
        & $python $auditLoggerPy audit --date $Date --sport NCAA
        if ($LASTEXITCODE -ne 0) { throw "analysis_audit_logger.py audit failed with exit code $LASTEXITCODE" }
    }

    # 4. Organize Desktop Today Audits folder
    Write-Output "[$(Get-Date -Format 'o')] Organizing Desktop Today for NCAA..."
    $organizerPy = Join-Path $outlierRepo "scripts\organize_desktop_today.py"
    if (Test-Path -LiteralPath $organizerPy) {
        & $python $organizerPy --sport NCAA --date $Date --skip-drive
        if ($LASTEXITCODE -ne 0) { throw "organize_desktop_today.py failed with exit code $LASTEXITCODE" }
    }

    # 5. Optional Antigravity chat notification / report display
    if ($SpawnAntigravityChat -or $env:SPAWN_ANTIGRAVITY_CHAT -eq "1") {
        $agentApi = "C:\Users\dasil\.gemini\antigravity\bin\agentapi.bat"
        if (Test-Path $agentApi) {
            Write-Output "[$(Get-Date -Format 'o')] Spawning Antigravity chat for NCAA Postgame Audit..."
            $chatPrompt = "The automated NCAA Football Postgame Audit has completed for $Date and auto-corrected the model directives.`n`nPlease read the latest audit in C:\Users\dasil\Dev\GitHub\cfb-analytics\data\reports\$Date\$Date-nightly-audit.md and present the Scorecard, Validation Metrics, and Hardwired Directives summary directly in this chat."
            & $agentApi new-conversation --title="NCAA Postgame Audit & Auto-Correction - $Date" -- $chatPrompt
        }
    }

    Write-Output "[$(Get-Date -Format 'o')] NCAA Nightly Postgame Audit completed successfully for $Date."
}
catch {
    Write-Error "[$(Get-Date -Format 'o')] NCAA Nightly Postgame Audit failed: $_"
    exit 1
}
