"""Launcher-run NFL and NBA scripts must write the tree the scheduler locked.

``invoke_scheduled_sports_job.ps1`` sets ``OUTLIER_SCHEDULED_REPO_ROOT`` and
takes the sport mutex for that root. ``refresh_nba_pack.ps1`` is the pattern:
honor the variable, otherwise the repo that contains the script (the canonical
checkout when the scheduled task runs there).
"""

from __future__ import annotations

import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

# Exact expression from scripts/refresh_nba_pack.ps1.
RESOLUTION = (
    "if ($env:OUTLIER_SCHEDULED_REPO_ROOT) { $env:OUTLIER_SCHEDULED_REPO_ROOT } "
    "else { Split-Path -Parent $PSScriptRoot }"
)

# Jobs the launcher starts, plus scripts those jobs (and the weekly task)
# invoke that assign a repo root of their own.
DELEGATES = (
    "refresh_nfl_pack.ps1",
    "run_nfl_weekly_snapshots.ps1",
    "snapshot_nba_repo.ps1",
)

HARDCODED = (
    '$repoRoot = "C:\\Users\\dasil\\Dev\\GitHub\\outlier"',
    '$outlierRepo = "C:\\Users\\dasil\\Dev\\GitHub\\outlier"',
)


def _read(name: str) -> str:
    return (SCRIPTS / name).read_text(encoding="utf-8")


def _launcher_nfl_nba_scripts() -> tuple[str, ...]:
    block = _read("invoke_scheduled_sports_job.ps1").split("ValidateSet(", 1)[1].split(")", 1)[0]
    names = re.findall(r'"(run_(?:nba|nfl)_[A-Za-z0-9_]+)"', block)
    assert names, "NFL/NBA launcher jobs missing from ValidateSet"
    return tuple(f"{name}.ps1" for name in names)


def test_scheduled_nfl_and_nba_scripts_use_the_launcher_repo_root():
    assert RESOLUTION in _read("refresh_nba_pack.ps1")
    missing: list[str] = []
    still_hardcoded: list[str] = []
    for name in _launcher_nfl_nba_scripts() + DELEGATES:
        text = _read(name)
        if RESOLUTION not in text:
            missing.append(name)
        if any(line in text for line in HARDCODED):
            still_hardcoded.append(name)
    assert not missing, f"missing launcher repo-root resolution: {missing}"
    assert not still_hardcoded, f"still hardcodes the canonical checkout: {still_hardcoded}"


def test_invoke_checked_stage_is_removed():
    text = _read("publication_guards.ps1")
    assert "function Invoke-CheckedStage" not in text
    assert r"0\s+matches" not in text
