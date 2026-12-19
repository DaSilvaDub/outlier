"""Tests for scripts/organize_desktop_today.py archive guards (disk-full incident 2026-11-03)."""

from __future__ import annotations

import os
import csv
import datetime
import hashlib
import json
import shutil
import sys
from collections import namedtuple
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import organize_desktop_today as org  # noqa: E402

GB = 1024**3
Usage = namedtuple("Usage", "total used free")


def _plenty(_path):
    return Usage(total=500 * GB, used=100 * GB, free=400 * GB)


def _seed_fresh(root: Path, sport: str = "NBA") -> Path:
    fresh = root / "Fresh_Data" / sport
    (fresh / "01_Packs").mkdir(parents=True)
    (fresh / "05_Audits").mkdir(parents=True)
    (fresh / "01_Packs" / "pack.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (fresh / "05_Audits" / "audit.md").write_text("# audit\n", encoding="utf-8")
    (fresh / "05_Audits" / "nba_trial_ledger.sqlite3").write_bytes(b"x" * 4096)
    (fresh / "05_Audits" / "nba_trial_ledger.sqlite3-wal").write_bytes(b"w" * 64)
    return fresh


def _runs(root: Path, sport: str = "NBA") -> list[Path]:
    older = root / "Older_Data" / sport
    return sorted(older.glob("Run_*")) if older.exists() else []


def test_archive_skips_database_files(tmp_path):
    _seed_fresh(tmp_path)
    result = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert result.status == "archived"
    (run,) = _runs(tmp_path)
    assert (run / "01_Packs" / "pack.csv").is_file()
    assert (run / "05_Audits" / "audit.md").is_file()
    assert not (run / "05_Audits" / "nba_trial_ledger.sqlite3").exists()
    assert not (run / "05_Audits" / "nba_trial_ledger.sqlite3-wal").exists()
    # Fresh copy of the ledger is left untouched.
    assert (tmp_path / "Fresh_Data" / "NBA" / "05_Audits" / "nba_trial_ledger.sqlite3").is_file()


def test_unchanged_fresh_tree_is_not_archived_twice(tmp_path):
    _seed_fresh(tmp_path)
    first = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)
    second = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert first.status == "archived"
    assert second.status == "unchanged"
    assert len(_runs(tmp_path)) == 1


def test_changed_file_triggers_new_archive(tmp_path):
    fresh = _seed_fresh(tmp_path)
    org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)
    pack = fresh / "01_Packs" / "pack.csv"
    pack.write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
    st = pack.stat()
    os.utime(pack, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    result = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert result.status == "archived"
    assert len(_runs(tmp_path)) == 2


def test_ledger_only_change_does_not_trigger_archive(tmp_path):
    fresh = _seed_fresh(tmp_path)
    org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)
    (fresh / "05_Audits" / "nba_trial_ledger.sqlite3").write_bytes(b"y" * 8192)

    result = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert result.status == "unchanged"


def test_low_disk_refuses_to_archive(tmp_path):
    _seed_fresh(tmp_path)

    def low(_path):
        return Usage(total=500 * GB, used=496 * GB, free=4 * GB)

    with pytest.raises(org.InsufficientDiskSpace, match="4.00 GB free"):
        org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=low, min_free_gb=5.0)
    assert _runs(tmp_path) == []


def _cloud_only(monkeypatch, *names: str, hydrates: bool):
    """Mark files with these names as OneDrive placeholders; reading one clears it if hydrates."""
    cloud = set(names)
    reads: list[str] = []

    def is_placeholder(path):
        return Path(path).name in cloud

    def hydrate(path):
        reads.append(Path(path).name)
        if not hydrates:
            raise OSError(379, "The operation is not supported by the cloud sync provider")
        cloud.discard(Path(path).name)

    monkeypatch.setattr(org, "_is_cloud_placeholder", is_placeholder)
    monkeypatch.setattr(org, "_hydrate", hydrate)
    monkeypatch.setattr(org.time, "sleep", lambda _s: None)
    return reads


def test_cloud_only_file_is_downloaded_before_archiving(tmp_path, monkeypatch):
    _seed_fresh(tmp_path)
    reads = _cloud_only(monkeypatch, "audit.md", hydrates=True)

    result = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert result.status == "archived"
    assert reads == ["audit.md"]
    (run,) = _runs(tmp_path)
    assert (run / "05_Audits" / "audit.md").is_file()


def test_unavailable_cloud_file_raises_clear_error_and_leaves_no_run(tmp_path, monkeypatch):
    _seed_fresh(tmp_path)
    reads = _cloud_only(monkeypatch, "audit.md", hydrates=False)

    with pytest.raises(org.CloudOnlyFilesError) as exc:
        org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    message = str(exc.value)
    assert "05_Audits/audit.md" in message
    assert "attrib +P -U" in message
    assert len(reads) == 3  # retried before giving up
    assert _runs(tmp_path) == []  # no half-built Run_ folder, no new baseline


def test_unchanged_tree_never_touches_cloud_files(tmp_path, monkeypatch):
    _seed_fresh(tmp_path)
    org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)
    reads = _cloud_only(monkeypatch, "audit.md", hydrates=False)

    result = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert result.status == "unchanged"
    assert reads == []


def test_main_returns_1_for_cloud_only_failure(tmp_path, monkeypatch, capsys):
    _seed_fresh(tmp_path)
    monkeypatch.setattr(org.shutil, "disk_usage", _plenty)
    _cloud_only(monkeypatch, "audit.md", hydrates=False)

    rc = org.main(["--sport", "NBA", "--today-root", str(tmp_path), "--no-compress"])

    assert rc == 1
    assert "cloud-only" in capsys.readouterr().err


def test_audit_wrapper_treats_organizer_failure_as_warning_exit_4():
    text = (REPO / "scripts" / "run_nba_audit.ps1").read_text(encoding="utf-8")
    organizer = text[text.index("organize_desktop_today.py"):]
    assert "$organizerFailed = $true" in organizer
    assert 'throw "organize_desktop_today.py' not in text
    # A genuinely incomplete report audit (exit 3) still outranks the staging warning (exit 4).
    assert organizer.index("exit 3") < organizer.index("exit 4")


def test_empty_fresh_tree_creates_subdirs_without_archive(tmp_path):
    result = org.archive_and_refresh_sport("NFL", today_root=tmp_path, disk_usage=_plenty)

    assert result.status == "empty"
    assert _runs(tmp_path, "NFL") == []
    for sub in org.SUBDIRS:
        assert (tmp_path / "Fresh_Data" / "NFL" / sub).is_dir()


def test_copy_failure_propagates_and_leaves_no_baseline(tmp_path, monkeypatch):
    _seed_fresh(tmp_path)

    def boom(*_a, **_k):
        raise shutil.Error([("src", "dst", "[WinError 112] There is not enough space on the disk")])

    monkeypatch.setattr(org.shutil, "copytree", boom)
    with pytest.raises(shutil.Error):
        org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    # A half-written run must not become the "unchanged" baseline for the next run.
    monkeypatch.undo()
    retry = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)
    assert retry.status == "archived"


def test_failed_copy_removes_its_partial_run_dir(tmp_path, monkeypatch):
    _seed_fresh(tmp_path)

    def boom(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(org.shutil, "copytree", boom)
    for _ in range(3):
        with pytest.raises(OSError):
            org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert _runs(tmp_path) == []


def test_corrupt_manifest_is_skipped_not_fatal(tmp_path):
    _seed_fresh(tmp_path)
    first = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)
    (first.archive_dir / org.MANIFEST_NAME).write_text('{"01_Packs/pack.csv": [8', encoding="utf-8")

    result = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert result.status == "archived"
    assert len(_runs(tmp_path)) == 2


def test_unreadable_manifest_is_skipped_not_fatal(tmp_path, monkeypatch):
    """OneDrive cloud-only placeholders raise [Errno 22] on read; that must not abort organizing."""
    _seed_fresh(tmp_path)
    first = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)
    bad = first.archive_dir / org.MANIFEST_NAME
    real_read_text = Path.read_text

    def flaky(self, *args, **kwargs):
        if self == bad:
            raise OSError(22, "Invalid argument")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky)
    result = org.archive_and_refresh_sport("NBA", today_root=tmp_path, disk_usage=_plenty)

    assert result.status == "archived"


def test_main_returns_nonzero_when_any_sport_fails(tmp_path, monkeypatch, capsys):
    _seed_fresh(tmp_path, "NBA")

    def low(_path):
        return Usage(total=500 * GB, used=499 * GB, free=1 * GB)

    monkeypatch.setattr(org.shutil, "disk_usage", low)
    rc = org.main(["--sport", "ALL", "--today-root", str(tmp_path)])

    assert rc == 1
    err = capsys.readouterr().err
    assert "NBA" in err and "Insufficient disk space" in err
    # Sports with nothing to archive still get their folders.
    assert (tmp_path / "Fresh_Data" / "NFL" / "01_Packs").is_dir()


def test_main_accepts_date_argument(tmp_path, monkeypatch):
    monkeypatch.setattr(org.shutil, "disk_usage", _plenty)
    assert org.main(["--sport", "NFL", "--date", "2026-11-04", "--today-root", str(tmp_path)]) == 0


# --- Fresh_Data staging (publication hold, no out-of-repo generators) -------------------


def _touch(path: Path, text: str = "a,b\n1,2\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _seal_nba(path: Path, date: str, text: str = "slate_date,player,game_time,recommended_side,recommended_odds,line\n") -> Path:
    _touch(path, text)
    count = len(list(csv.DictReader(text.splitlines())))
    _touch(path.with_suffix(".status.json"), json.dumps({
        "slate_date": date, "row_count": count, "actionable_rows": count,
        "status": "ready" if count else "awaiting_odds",
        "csv_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }))
    return path


def test_is_current_artifact_keeps_undated_and_active_dates_only():
    dates = ["2026-11-10"]
    assert org.is_current_artifact("nba_only.csv", dates)
    assert org.is_current_artifact("nba_only_2026-11-10.csv", dates)
    assert not org.is_current_artifact("nba_only_2026-11-03.csv", dates)


def test_nba_sources_come_only_from_repo_exports(tmp_path):
    exports = tmp_path / "data" / "NBA" / "exports"
    _seal_nba(exports / "nba_only.csv", "2026-11-10")
    _touch(exports / "NBA_100_hit_rate.csv")
    _seal_nba(exports / "nba_only_2026-11-10.csv", "2026-11-10")
    _touch(exports / "nba_only_2026-11-03.csv")

    names = sorted(src.name for src, sub in org.nba_sources(tmp_path, "2026-11-10"))

    assert names == ["nba_only.csv", "nba_only.status.json", "nba_only_2026-11-10.csv", "nba_only_2026-11-10.status.json"]


def test_organizer_has_no_out_of_repo_generator_path():
    import ast

    tree = ast.parse((REPO / "scripts" / "organize_desktop_today.py").read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in (node.names if isinstance(node, ast.Import) else [ast.alias(node.module or "")])
    }
    string_literals = [
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    path_literals = [s for s in string_literals if s.startswith(("C:\\", "G:\\"))]

    assert "export_deliverables" not in imported
    assert not any(".gemini" in s or "nba-props-pipeline" in s for s in path_literals)


def test_nfl_sources_route_reports_and_audits(tmp_path):
    _touch(tmp_path / "data" / "NFL" / "exports" / "NFL_100_hit_rate.csv")
    _touch(tmp_path / "data" / "NFL" / "normalized" / "nfl_props_2026-11-10.json")
    _touch(tmp_path / "data" / "NFL" / "normalized" / "nfl_props_latest.json")  # not staged
    _touch(tmp_path / "reports" / "NFL" / "2026-11-10_master_daily_report.md")
    _touch(tmp_path / "reports" / "NFL" / "2026-11-10_Postgame_Prediction_Audit.md")

    routed = {src.name: sub for src, sub in org.nfl_sources(tmp_path, "2026-11-10")}

    assert routed == {
        "NFL_100_hit_rate.csv": "01_Packs",
        "nfl_props_2026-11-10.json": "02_Full_Pipeline",
        "2026-11-10_master_daily_report.md": "04_Reports",
        "2026-11-10_Postgame_Prediction_Audit.md": "05_Audits",
    }


def test_ncaa_lookahead_finds_next_slate_in_any_year(tmp_path):
    reports = tmp_path / "data" / "reports"
    _touch(reports / "2026-12-31" / "2026-12-31-master-v2-sim.json", '{"games": []}')
    _touch(reports / "2027-01-01" / "2027-01-01-master-v2-sim.json", '{"games": [1]}')

    assert org.ncaa_active_dates(tmp_path, "2026-12-31") == ["2026-12-31", "2027-01-01"]


def test_ncaa_lookahead_corrupt_sim_raises(tmp_path):
    _touch(tmp_path / "data" / "reports" / "2026-11-10" / "2026-11-10-master-v2-sim.json", "{bad")
    with pytest.raises(org.OrganizerError):
        org.ncaa_active_dates(tmp_path, "2026-11-10")


def test_populate_copies_into_every_root(tmp_path):
    repo = tmp_path / "repo"
    _seal_nba(repo / "data" / "NBA" / "exports" / "nba_only.csv", "2026-11-10")
    local, drive = tmp_path / "local", tmp_path / "drive"

    copied = org.populate_sport_deliverables(
        "NBA", "2026-11-10", [local, drive], repo_root=repo, cfb_root=tmp_path / "nocfb"
    )

    assert copied == 4
    for root in (local, drive):
        assert (root / "Fresh_Data" / "NBA" / "01_Packs" / "nba_only.csv").is_file()


def test_staging_roots_skip_drive_is_local_only(tmp_path, monkeypatch):
    monkeypatch.setattr(org, "get_drive_today", lambda: tmp_path / "drive")
    assert org.resolve_staging_roots(tmp_path, skip_drive=True) == ([tmp_path], False)


def test_staging_roots_hold_blocks_drive(tmp_path, monkeypatch):
    monkeypatch.setattr(org, "get_drive_today", lambda: tmp_path / "drive")
    monkeypatch.setattr(org, "publication_hold_active", lambda _root: True)
    assert org.resolve_staging_roots(tmp_path, skip_drive=False) == ([tmp_path], True)


def test_staging_roots_unreadable_hold_is_treated_as_held(tmp_path, monkeypatch):
    def broken(_root):
        raise org.PublicationHoldError("bad json")

    monkeypatch.setattr(org, "get_drive_today", lambda: tmp_path / "drive")
    monkeypatch.setattr(org, "publication_hold_active", broken)
    assert org.resolve_staging_roots(tmp_path, skip_drive=False) == ([tmp_path], True)


def test_staging_roots_no_hold_includes_drive(tmp_path, monkeypatch):
    monkeypatch.setattr(org, "get_drive_today", lambda: tmp_path / "drive")
    monkeypatch.setattr(org, "publication_hold_active", lambda _root: False)
    roots, held = org.resolve_staging_roots(tmp_path, skip_drive=False)
    assert roots == [tmp_path, tmp_path / "drive"] and held is False


def test_main_exits_3_when_drive_is_held(tmp_path, monkeypatch):
    monkeypatch.setattr(org.shutil, "disk_usage", _plenty)
    monkeypatch.setattr(org, "DESKTOP_TODAY", tmp_path)
    monkeypatch.setattr(org, "get_drive_today", lambda: tmp_path / "drive")
    monkeypatch.setattr(org, "publication_hold_active", lambda _root: True)
    staged: list[list[Path]] = []
    monkeypatch.setattr(
        org, "populate_sport_deliverables", lambda sp, d, roots: staged.append(roots) or 0
    )

    rc = org.main(["--sport", "NBA", "--date", "2026-11-10", "--today-root", str(tmp_path)])

    assert rc == org.DRIVE_HELD_EXIT
    assert staged == [[tmp_path]]  # local staging still happened, Drive did not


def test_main_rejects_invalid_date(tmp_path):
    with pytest.raises(SystemExit):
        org.main(["--sport", "NBA", "--date", "11/10/2026", "--today-root", str(tmp_path)])


def test_header_only_csv_is_not_staged(tmp_path):
    exports = tmp_path / "data" / "NCAAFB" / "exports"
    _touch(exports / "ncaafb_only.csv", "player,market\n")  # empty today
    _touch(exports / "ncaafb_only_2026-11-11.csv", "player,market\nA,B\n")  # lookahead slate

    names = [src.name for src, _ in org._current_exports(exports, ["2026-11-10", "2026-11-11"])]

    assert names == ["ncaafb_only_2026-11-11.csv"]


def test_csv_with_stale_slate_date_column_is_not_staged(tmp_path):
    exports = tmp_path / "data" / "NBA" / "exports"
    _touch(exports / "NBA_100_hit_rate.csv", "slate_date,player\n2026-11-09,A\n")
    assert org.nba_sources(tmp_path, "2026-11-10") == []

    _touch(exports / "NBA_100_hit_rate.csv", "slate_date,player\n2026-11-10,A\n")
    assert org.nba_sources(tmp_path, "2026-11-10") == []  # date alone does not establish readiness


def test_all_csv_rows_must_match_active_dates(tmp_path):
    path = _touch(tmp_path / "mixed.csv", "slate_date,player\n2026-11-10,A\n2026-11-09,B\n")
    assert not org.is_stageable_csv(path, ["2026-11-10"])


def test_empty_current_nba_bundle_replaces_old_csv_and_summary(tmp_path):
    repo = tmp_path / "repo"
    exports = repo / "data" / "NBA" / "exports"
    current = _seal_nba(exports / "nba_only.csv", "2026-11-23")
    _touch(exports / "nba_only_filter_summary_2026-11-23.json", '{"slate_date":"2026-11-23","after_rows":0}')
    for destination in (tmp_path / "desktop", tmp_path / "drive"):
        pack_dir = destination / "Fresh_Data" / "NBA" / "01_Packs"
        _touch(pack_dir / "nba_only.csv", "slate_date,player\n2026-11-22,A\n")
        org.populate_sport_deliverables("NBA", "2026-11-23", [destination], repo_root=repo)
        assert (pack_dir / "nba_only.csv").read_bytes() == current.read_bytes()
        assert json.loads((pack_dir / "nba_only_filter_summary_2026-11-23.json").read_text())["after_rows"] == 0


@pytest.mark.parametrize("defect", ["hash", "count", "summary", "mixed_date", "started", "unpriced"])
def test_nba_bundle_rejects_inconsistency_before_copy(tmp_path, defect):
    repo = tmp_path / "repo"
    exports = repo / "data" / "NBA" / "exports"
    quote_time = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)).isoformat()
    row = f"2099-11-23,A,2099-11-23T23:00:00Z,OVER,-110,20.5,{quote_time}\n"
    if defect == "mixed_date":
        row += f"2099-11-22,B,2099-11-22T23:00:00Z,OVER,-110,20.5,{quote_time}\n"
    if defect == "started":
        row = row.replace("2099-11-23T23:00:00Z", "2026-11-22T23:00:00Z")
    if defect == "unpriced":
        row = row.replace("-110", "")
    pack = _seal_nba(exports / "nba_only.csv", "2099-11-23", "slate_date,player,game_time,recommended_side,recommended_odds,line,quote_timestamp\n" + row)
    if defect in {"hash", "count"}:
        status = json.loads(pack.with_suffix(".status.json").read_text())
        status["csv_sha256" if defect == "hash" else "row_count"] = "bad" if defect == "hash" else 99
        pack.with_suffix(".status.json").write_text(json.dumps(status))
    if defect == "summary":
        _touch(exports / "nba_only_filter_summary_2099-11-23.json", '{"after_rows":99}')
    destination = tmp_path / "desktop"
    with pytest.raises(org.OrganizerError):
        org.populate_sport_deliverables("NBA", "2099-11-23", [destination], repo_root=repo)
    assert not (destination / "Fresh_Data" / "NBA" / "01_Packs").exists()


def test_nba_destination_corruption_is_reported(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _seal_nba(repo / "data" / "NBA" / "exports" / "nba_only.csv", "2026-11-23")
    real_copy = org.safe_copy

    def corrupt(src, dst):
        real_copy(src, dst)
        if dst.suffix == ".csv":
            dst.write_text("slate_date,player\n2026-11-22,A\n", encoding="utf-8")

    monkeypatch.setattr(org, "safe_copy", corrupt)
    with pytest.raises(org.OrganizerError, match="differs from source"):
        org.populate_sport_deliverables("NBA", "2026-11-23", [tmp_path / "desktop"], repo_root=repo)


@pytest.mark.parametrize("defect", ["wrong_date", "missing_date", "wrong_hash"])
def test_nba_summary_matching_count_does_not_prove_current_bundle(tmp_path, defect):
    repo = tmp_path / "repo"
    exports = repo / "data" / "NBA" / "exports"
    pack = _seal_nba(exports / "nba_only.csv", "2026-11-23")
    summary = {"after_rows": 0, "slate_date": "2026-11-23", "csv_sha256": hashlib.sha256(pack.read_bytes()).hexdigest()}
    if defect == "wrong_date":
        summary["slate_date"] = "2026-11-22"
    elif defect == "missing_date":
        del summary["slate_date"]
    else:
        summary["csv_sha256"] = "wrong"
    _touch(exports / "nba_only_filter_summary_2026-11-23.json", json.dumps(summary))
    with pytest.raises(org.OrganizerError, match="summary disagrees"):
        org.populate_sport_deliverables("NBA", "2026-11-23", [tmp_path / "desktop"], repo_root=repo)


def test_ready_nba_bundle_with_fresh_quote_is_staged(tmp_path):
    repo = tmp_path / "repo"
    quote_time = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)).isoformat()
    pack = _seal_nba(
        repo / "data" / "NBA" / "exports" / "nba_only.csv", "2099-11-23",
        "slate_date,player,game_time,recommended_side,recommended_odds,line,quote_timestamp\n"
        f"2099-11-23,A,2099-11-23T23:00:00Z,OVER,-110,20.5,{quote_time}\n",
    )
    destination = tmp_path / "desktop"
    assert org.populate_sport_deliverables("NBA", "2099-11-23", [destination], repo_root=repo) == 2
    assert (destination / "Fresh_Data" / "NBA" / "01_Packs" / "nba_only.csv").read_bytes() == pack.read_bytes()


# --- Older_Data compression hook ----------------------------------------------------------


def _old_run(root: Path, name: str, sport: str = "NBA", *, manifest: bool = True) -> Path:
    run = root / "Older_Data" / sport / name
    (run / "01_Packs").mkdir(parents=True)
    (run / "01_Packs" / "pack.csv").write_bytes(b"a,b\n1,2\n")
    if manifest:
        (run / "_archive_manifest.json").write_text("{}", encoding="utf-8")
    return run


def test_main_zips_old_runs_after_organizing(tmp_path, monkeypatch):
    monkeypatch.setattr(org.shutil, "disk_usage", _plenty)
    old = _old_run(tmp_path, "Run_2020-01-01_000000")
    newest = _old_run(tmp_path, "Run_2020-01-02_000000")

    assert org.main(["--sport", "NBA", "--date", "2026-11-04", "--today-root", str(tmp_path)]) == 0

    assert not old.exists()
    assert (tmp_path / "Older_Data" / "NBA" / "Run_2020-01-01_000000.zip").is_file()
    assert newest.is_dir()  # newest complete run stays a folder


def test_main_no_compress_leaves_old_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(org.shutil, "disk_usage", _plenty)
    old = _old_run(tmp_path, "Run_2020-01-01_000000")
    _old_run(tmp_path, "Run_2020-01-02_000000")

    rc = org.main(
        ["--sport", "NBA", "--date", "2026-11-04", "--today-root", str(tmp_path), "--no-compress"]
    )

    assert rc == 0 and old.is_dir()


def test_compression_failure_never_fails_the_organizer(tmp_path, monkeypatch, capsys):
    import archive_older_data

    monkeypatch.setattr(org.shutil, "disk_usage", _plenty)

    def boom(*_a, **_k):
        raise RuntimeError("simulated")

    monkeypatch.setattr(archive_older_data, "archive_older_data", boom)

    assert org.main(["--sport", "NBA", "--date", "2026-11-04", "--today-root", str(tmp_path)]) == 0
    assert "compression skipped" in capsys.readouterr().err


def test_nba_stages_verified_empty_pack_when_synced_archive_is_unreadable(tmp_path, monkeypatch):
    slate_date = "2026-12-03"
    synced = tmp_path / "OneDrive" / "Today"
    local = tmp_path / "Desktop" / "Today"
    drive = tmp_path / "drive"
    repo = tmp_path / "repo"
    pack = repo / "data" / "NBA" / "exports" / "nba_only.csv"
    _seal_nba(pack, slate_date)
    stale = synced / "Fresh_Data" / "NBA" / "01_Packs" / "older.csv"
    _touch(stale, "existing archive input")

    real_copytree = org.shutil.copytree

    def copy_archive(source, destination, **kwargs):
        if source.is_relative_to(synced):
            raise org.shutil.Error([(str(stale), str(destination), "Invalid argument")])
        return real_copytree(source, destination, **kwargs)

    real_populate = org.populate_sport_deliverables
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(org, "DESKTOP_TODAY", synced)
    monkeypatch.setattr(org.shutil, "disk_usage", _plenty)
    monkeypatch.setattr(org.shutil, "copytree", copy_archive)
    monkeypatch.setattr(org, "get_drive_today", lambda: drive)
    monkeypatch.setattr(org, "publication_hold_active", lambda _root: False)
    monkeypatch.setattr(
        org,
        "populate_sport_deliverables",
        lambda sport, date, roots: real_populate(sport, date, roots, repo_root=repo),
    )

    assert org.main([
        "--sport", "NBA", "--date", slate_date, "--today-root", str(synced),
        "--nba-local-fallback", "--no-compress",
    ]) == 0
    assert stale.read_text() == "existing archive input"
    assert not list((synced / "Older_Data" / "NBA").glob("Run_*"))
    for root in (local, drive):
        assert org.verify_nba_csv(root / "Fresh_Data" / "NBA" / "01_Packs" / pack.name, slate_date) == 0
