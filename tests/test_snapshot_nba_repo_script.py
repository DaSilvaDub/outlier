"""Disk budget of scripts/snapshot_nba_repo.ps1.

Each scheduled NBA run used to copy the full shadow ledger (~3 GB) and every
historical capture bundle into a new Desktop folder, twice a day. These tests
drive the real script against temp folders and pin the bounded behaviour:
ledger pointer instead of a copy, slate-scoped bundles, and age-based retention.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = REPO_ROOT / "scripts" / "snapshot_nba_repo.ps1"


def _pwsh() -> str:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell is None:
        pytest.skip("PowerShell unavailable")
    return shell


def _today_et() -> str:
    return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")


def _make_nba_data(root: Path, today: str) -> Path:
    data = root / "nba_data"
    ledger = data / "ledger" / "feedback.sqlite3"
    ledger.parent.mkdir(parents=True)
    ledger.write_bytes(b"x" * 4096)

    runs = data / "bundles" / "capture" / "runs"
    fresh = runs / f"{today}_062047_live_aaaa"
    stale = runs / "2020-01-01_062047_live_bbbb"
    for run in (fresh, stale):
        (run / "raw").mkdir(parents=True)
        (run / "raw" / "outlier_nba_raw.json").write_text("{}", encoding="utf-8")
    old = time.time() - 10 * 86400
    for path in (stale / "raw" / "outlier_nba_raw.json", stale / "raw", stale):
        os.utime(path, (old, old))
    return data


def _run(tmp_path: Path, today: str, *extra: str) -> tuple[Path, subprocess.CompletedProcess]:
    data = _make_nba_data(tmp_path, today)
    repo = tmp_path / "repo"
    repo.mkdir()
    out = tmp_path / "out"
    (out / "NBA_Pipeline_Run_2020-01-01_060000ET").mkdir(parents=True)
    recent = (datetime.now(ZoneInfo("America/New_York")) - timedelta(days=2)).strftime("%Y-%m-%d")
    (out / f"NBA_Pipeline_Run_{recent}_060000ET").mkdir()

    env = {
        **os.environ,
        "OUTLIER_SCHEDULED_REPO_ROOT": str(repo),
        "OUTLIER_NBA_DATA_DIR": str(data),
    }
    cmd = [
        _pwsh(),
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SNAPSHOT),
        "-Date",
        today,
        "-OutputRoot",
        str(out),
        *extra,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return out, proc


def _new_run_dir(out: Path, today: str) -> Path:
    matches = [p for p in out.iterdir() if p.name.startswith(f"NBA_Pipeline_Run_{today}_")]
    assert len(matches) == 1, [p.name for p in out.iterdir()]
    return matches[0]


def test_ledger_is_a_pointer_not_a_copy(tmp_path: Path) -> None:
    today = _today_et()
    out, _ = _run(tmp_path, today)
    ledger_dir = _new_run_dir(out, today) / "Ledger"

    assert not (ledger_dir / "feedback.sqlite3").exists()
    pointer = json.loads((ledger_dir / "ledger_pointer.json").read_text(encoding="utf-8-sig"))
    assert pointer["bytes"] == 4096
    assert pointer["path"].endswith("feedback.sqlite3")


def test_include_ledger_restores_full_copy(tmp_path: Path) -> None:
    today = _today_et()
    out, _ = _run(tmp_path, today, "-IncludeLedger")
    copied = _new_run_dir(out, today) / "Ledger" / "feedback.sqlite3"
    assert copied.stat().st_size == 4096


def test_bundles_are_slate_scoped(tmp_path: Path) -> None:
    today = _today_et()
    out, _ = _run(tmp_path, today)
    runs = _new_run_dir(out, today) / "Bundles" / "capture" / "runs"

    names = sorted(p.name for p in runs.iterdir())
    assert names == [f"{today}_062047_live_aaaa"]


def test_retention_removes_only_expired_runs(tmp_path: Path) -> None:
    today = _today_et()
    out, proc = _run(tmp_path, today)

    names = {p.name for p in out.iterdir()}
    assert "NBA_Pipeline_Run_2020-01-01_060000ET" not in names
    assert len(names) == 2  # the 2-day-old run and the new one
    assert "[retention] removed NBA_Pipeline_Run_2020-01-01_060000ET" in proc.stdout


def test_retention_zero_disables_pruning(tmp_path: Path) -> None:
    today = _today_et()
    out, _ = _run(tmp_path, today, "-RetainDays", "0")
    assert (out / "NBA_Pipeline_Run_2020-01-01_060000ET").exists()


def test_retention_preserves_unrelated_and_unverified_directories(tmp_path: Path) -> None:
    out = tmp_path / "out"
    protected = [
        "NBA_Pipeline_Run_2020-01-01_notes",
        "NBA_Pipeline_Run_2020-01-01_123456ET",
        "NBA_Pipeline_Run_2020-01-01_123457ET_backup",
        "NBA_Pipeline_Run_2020-01-01_123458ET_partial",
    ]
    for name in protected:
        folder = out / name
        folder.mkdir(parents=True)
        (folder / "keep.txt").write_text("keep", encoding="utf-8")
    (out / protected[2] / "summary.json").write_text(
        json.dumps({"folder": "different", "date": "2020-01-01"}), encoding="utf-8"
    )
    (out / protected[3] / "summary.json").write_text("{", encoding="utf-8")
    expired = out / "NBA_Pipeline_Run_2020-01-01_123459ET_early"
    expired.mkdir()
    (expired / "summary.json").write_text(
        json.dumps({"folder": expired.name, "date": "2020-01-01"}), encoding="utf-8"
    )

    _run(tmp_path, _today_et())

    for name in protected:
        assert (out / name / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not expired.exists()


def test_retention_ignores_invalid_calendar_dates(tmp_path: Path) -> None:
    malformed = tmp_path / "out" / "NBA_Pipeline_Run_2020-02-31_060000ET"
    malformed.mkdir(parents=True)
    _run(tmp_path, _today_et())
    assert malformed.is_dir()


def test_retention_skips_nested_links(tmp_path: Path) -> None:
    expired = tmp_path / "out" / "NBA_Pipeline_Run_2020-01-01_123459ET"
    nested = expired / "Bundles"
    nested.mkdir(parents=True)
    (expired / "summary.json").write_text(
        json.dumps({"folder": expired.name, "date": "2020-01-01"}), encoding="utf-8"
    )
    external = tmp_path / "other"
    external.mkdir()
    sentinel = external / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    try:
        (nested / "link").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    _run(tmp_path, _today_et())
    assert (nested / "link").is_symlink()
    assert sentinel.read_text(encoding="utf-8") == "keep"
