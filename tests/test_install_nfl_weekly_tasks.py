"""Regression guards for scripts/run_nfl_weekly_snapshots.ps1 (-Install) and the NCAA no-slate exit."""

from __future__ import annotations

import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _read(name: str) -> str:
    return (SCRIPTS / name).read_text(encoding="utf-8")


def test_nfl_weekly_tasks_catch_up_and_run_on_battery():
    script = _read("run_nfl_weekly_snapshots.ps1")
    # schtasks /Create defaults refuse to start on battery and skip missed runs, which left
    # the Tue PM and Thu tasks with no run at all on a laptop.
    assert "schtasks /Create /TN" not in script
    assert "Register-ScheduledTask -TaskName $task.Name" in script
    for setting in ("-StartWhenAvailable", "-AllowStartIfOnBatteries", "-DontStopIfGoingOnBatteries",
                    "-RunOnlyIfNetworkAvailable", "-MultipleInstances IgnoreNew", "-RestartCount 3"):
        assert setting in script


def test_nfl_weekly_time_limit_covers_every_retry_attempt():
    script = _read("run_nfl_weekly_snapshots.ps1")
    # Three attempts plus two 120s waits must fit inside the task's execution limit.
    assert "-ExecutionTimeLimit (New-TimeSpan -Hours 3)" in script
    assert "$maxAttempts = 3" in script


def test_nfl_weekly_tasks_keep_their_names_and_times():
    script = _read("run_nfl_weekly_snapshots.ps1")
    for name, day, time in [
        ("Tue AM", "Tuesday", "10:00"), ("Tue PM", "Tuesday", "18:00"), ("Thu", "Thursday", "15:00"),
        ("Sun", "Sunday", "10:30"), ("Mon", "Monday", "15:00"),
    ]:
        assert re.search(rf'Name = "Outlier NFL Weekly - {name}";\s+Day = "{day}";\s+Time = "{time}"', script)


def test_nfl_weekly_run_retries_before_reporting_failure():
    script = _read("run_nfl_weekly_snapshots.ps1")
    assert "$maxAttempts = 3" in script
    assert "Start-Sleep -Seconds 120" in script
    assert "Write-WeeklyStatus -Status \"failed\"" in script


def test_ncaa_empty_slate_is_a_clean_skip_not_a_failure():
    refresh = _read("refresh_ncaa_pack.ps1")
    assert "NCAA-NO-SLATE" in refresh
    assert "exit 4" in refresh
    # The disk-space violation keeps exit 2; the empty slate must not reuse it.
    assert refresh.count("exit 2") == 1
    for wrapper in ("run_ncaa_pack_refresh.ps1", "run_ncaa_full_pipeline.ps1"):
        text = _read(wrapper)
        assert "$LASTEXITCODE -eq 4" in text
        assert text.index("$LASTEXITCODE -eq 4") < text.index("refresh_ncaa_pack.ps1 failed")
