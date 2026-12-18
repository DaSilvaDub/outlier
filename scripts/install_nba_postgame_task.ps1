$ErrorActionPreference = "Stop"

# Registers "Outlier NBA Postgame Matchup" to run every 30 min from 15:00 to 01:30 ET
# so completed NBA games are backfilled, settled, and audited automatically after each matchup.

$scripts = "C:\Users\dasil\Dev\GitHub\outlier\scripts"
$runner = Join-Path $scripts "run_nba_postgame_matchup.ps1"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`"" `
    -WorkingDirectory $scripts

$trigger = New-ScheduledTaskTrigger -Daily -At "15:00"
$repeat = New-ScheduledTaskTrigger -Once -At "15:00" `
    -RepetitionInterval (New-TimeSpan -Minutes 30) -RepetitionDuration (New-TimeSpan -Hours 11)
$trigger.Repetition = $repeat.Repetition

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

Register-ScheduledTask -TaskName "Outlier NBA Postgame Matchup" `
    -Action $action -Trigger $trigger -Settings $settings `
    -Description "Automatic post-matchup NBA backfill, ledger settlement, and shadow-lean audit every 30 min (15:00-02:00)." `
    -Force | Out-Null

Write-Output "Registered: Outlier NBA Postgame Matchup"
