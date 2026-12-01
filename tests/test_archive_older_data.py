"""Tests for scripts/archive_older_data.py (zip old Older_Data run folders, never lose data)."""

from __future__ import annotations

import datetime
import sys
import zipfile
from collections import namedtuple
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import archive_older_data as arc  # noqa: E402

GB = 1024**3
Usage = namedtuple("Usage", "total used free")
NOW = datetime.datetime(2026, 11, 30, 12, 0, 0)


def _plenty(_path):
    return Usage(total=500 * GB, used=100 * GB, free=400 * GB)


def _tight(_path):
    return Usage(total=500 * GB, used=499 * GB, free=1 * GB)


def _seed_run(root: Path, name: str, sport: str = "NFL", *, manifest: bool = True) -> Path:
    run = root / "Older_Data" / sport / name
    (run / "01_Packs").mkdir(parents=True)
    (run / "05_Audits").mkdir(parents=True)
    (run / "01_Packs" / "pack.json").write_text('{"a": 1}\n' * 200, encoding="utf-8")
    (run / "05_Audits" / "audit.md").write_bytes(b"# audit\n")  # bytes: no CRLF translation
    (run / "05_Audits" / "empty.txt").write_bytes(b"")
    if manifest:
        (run / "_archive_manifest.json").write_text("{}", encoding="utf-8")
    return run


def _apply(root: Path, **kw):
    kw.setdefault("disk_usage", _plenty)
    return arc.archive_older_data(root, keep_days=3, apply=True, now=NOW, **kw)


def test_dry_run_changes_nothing(tmp_path):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")  # newest, protected

    summary = arc.archive_older_data(tmp_path, keep_days=3, apply=False, now=NOW)

    assert summary.planned == 1
    assert summary.zipped == 0
    assert old.is_dir()
    assert not list((tmp_path / "Older_Data" / "NFL").glob("*.zip"))


def test_apply_zips_old_run_and_removes_folder(tmp_path):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")

    summary = _apply(tmp_path)

    zip_path = tmp_path / "Older_Data" / "NFL" / "Run_2026-11-09_043025.zip"
    assert summary.zipped == 1 and summary.errors == []
    assert not old.exists()
    with zipfile.ZipFile(zip_path) as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        assert "Run_2026-11-09_043025/01_Packs/pack.json" in names
        assert "Run_2026-11-09_043025/05_Audits/empty.txt" in names
        assert zf.read("Run_2026-11-09_043025/05_Audits/audit.md") == b"# audit\n"
    assert summary.bytes_after < summary.bytes_before


def test_recent_runs_stay_as_folders(tmp_path):
    _seed_run(tmp_path, "Run_2026-11-09_043025")
    recent = _seed_run(tmp_path, "Run_2026-11-28_120000")  # 2 days old
    _seed_run(tmp_path, "Run_2026-11-29_163142")

    _apply(tmp_path)

    assert recent.is_dir()


def test_newest_complete_run_is_kept_even_when_old(tmp_path):
    # The organizer compares Fresh_Data to the newest complete run's manifest, so keep it.
    only = _seed_run(tmp_path, "Run_2026-11-09_043025")

    summary = _apply(tmp_path)

    assert only.is_dir()
    assert summary.planned == 0


def test_incomplete_newest_run_does_not_become_the_protected_baseline(tmp_path):
    complete = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-10_043025", manifest=False)

    _apply(tmp_path)

    assert complete.is_dir()  # newest *complete* run is the baseline
    assert not (tmp_path / "Older_Data" / "NFL" / "Run_2026-11-10_043025").exists()


def test_failed_verification_keeps_source_and_leaves_no_zip(tmp_path, monkeypatch):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")

    def boom(*_a, **_k):
        raise arc.ArchiveVerificationError("simulated mismatch")

    monkeypatch.setattr(arc, "verify_zip", boom)
    summary = _apply(tmp_path)

    assert summary.zipped == 0 and len(summary.errors) == 1
    assert old.is_dir()
    assert not list((tmp_path / "Older_Data" / "NFL").glob("*.zip*"))


def test_existing_matching_zip_is_reused_and_source_removed(tmp_path):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")
    zip_path = tmp_path / "Older_Data" / "NFL" / "Run_2026-11-09_043025.zip"
    arc.write_zip(old, zip_path)

    summary = _apply(tmp_path)

    assert summary.errors == []
    assert not old.exists()
    assert zip_path.is_file()


def test_existing_mismatching_zip_is_never_overwritten(tmp_path):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")
    zip_path = tmp_path / "Older_Data" / "NFL" / "Run_2026-11-09_043025.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("Run_2026-11-09_043025/other.txt", "different")
    before = zip_path.read_bytes()

    summary = _apply(tmp_path)

    assert len(summary.errors) == 1
    assert old.is_dir()
    assert zip_path.read_bytes() == before


def test_cloud_only_placeholder_runs_are_skipped(tmp_path, monkeypatch):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")
    monkeypatch.setattr(arc, "_is_cloud_placeholder", lambda _p: True)

    summary = _apply(tmp_path)

    assert summary.skipped_cloud_only == 1 and summary.zipped == 0
    assert old.is_dir()


def test_low_disk_space_stops_before_writing(tmp_path):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")

    summary = _apply(tmp_path, disk_usage=_tight, min_free_gb=5.0)

    assert summary.zipped == 0 and len(summary.errors) == 1
    assert "disk space" in summary.errors[0].lower()
    assert old.is_dir()


def test_non_run_entries_are_ignored(tmp_path):
    older = tmp_path / "Older_Data" / "NFL"
    (older / "notes").mkdir(parents=True)
    (older / "notes" / "keep.txt").write_text("x", encoding="utf-8")
    (older / "Run_undated").mkdir()
    (older / "stray.zip").write_bytes(b"not a zip")

    summary = _apply(tmp_path)

    assert summary.planned == 0
    assert (older / "notes" / "keep.txt").is_file()
    assert (older / "Run_undated").is_dir()


def test_second_apply_is_a_noop(tmp_path):
    _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")

    _apply(tmp_path)
    summary = _apply(tmp_path)

    assert summary.planned == 0 and summary.errors == []


def test_suffixed_run_names_are_recognised(tmp_path):
    _seed_run(tmp_path, "Run_2026-11-09_043025_1")
    _seed_run(tmp_path, "Run_2026-11-29_163142")

    summary = _apply(tmp_path)

    assert summary.zipped == 1
    assert (tmp_path / "Older_Data" / "NFL" / "Run_2026-11-09_043025_1.zip").is_file()


def test_cli_dry_run_exit_zero_and_apply_error_exit_one(tmp_path, capsys):
    _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")

    assert arc.main(["--today-root", str(tmp_path), "--keep-days", "3"]) == 0
    assert "dry run" in capsys.readouterr().out.lower()
    assert (tmp_path / "Older_Data" / "NFL" / "Run_2026-11-09_043025").is_dir()


@pytest.mark.parametrize("bad", ["-1", "abc"])
def test_cli_rejects_bad_keep_days(tmp_path, bad):
    with pytest.raises(SystemExit):
        arc.main(["--today-root", str(tmp_path), "--keep-days", bad])


def test_write_zip_refuses_to_overwrite_existing_zip(tmp_path):
    run = _seed_run(tmp_path, "Run_2026-11-09_043025")
    zip_path = tmp_path / "Older_Data" / "NFL" / "Run_2026-11-09_043025.zip"
    zip_path.write_bytes(b"keep me")

    with pytest.raises(arc.ArchiveError):
        arc.write_zip(run, zip_path)

    assert zip_path.read_bytes() == b"keep me"


def test_empty_leftover_folder_with_zip_is_not_a_candidate(tmp_path):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")
    _apply(tmp_path)
    old.mkdir()  # simulate the shell a sync filter would not let us delete

    summary = _apply(tmp_path)

    assert summary.planned == 0 and summary.errors == []


def test_undeletable_empty_folder_after_verified_zip_counts_as_zipped(tmp_path, monkeypatch):
    old = _seed_run(tmp_path, "Run_2026-11-09_043025")
    _seed_run(tmp_path, "Run_2026-11-29_163142")

    def fake_remove(path, **_k):
        for f in sorted(path.rglob("*"), reverse=True):
            f.unlink() if f.is_file() else f.rmdir()
        raise PermissionError("[WinError 5] Access is denied")

    monkeypatch.setattr(arc, "_remove_tree", fake_remove)
    summary = _apply(tmp_path)

    assert summary.zipped == 1 and summary.errors == []
    assert old.is_dir() and not any(old.iterdir())


def test_time_budget_defers_remaining_runs(tmp_path):
    for name in ("Run_2026-11-09_043025", "Run_2026-11-10_043025", "Run_2026-11-11_043025"):
        _seed_run(tmp_path, name)
    _seed_run(tmp_path, "Run_2026-11-29_163142")  # newest, protected
    ticks = iter([0.0, 0.0, 100.0, 100.0, 100.0, 100.0])

    summary = _apply(tmp_path, max_seconds=50, clock=lambda: next(ticks))

    assert summary.planned == 3
    assert summary.zipped == 1
    assert summary.deferred == 2
    assert len(list((tmp_path / "Older_Data" / "NFL").glob("*.zip"))) == 1
