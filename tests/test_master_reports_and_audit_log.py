"""Unit tests for cross-sport master report generation, Desktop/Drive deliverables export, and analysis audit logging."""

from __future__ import annotations

import json
import sys
from pathlib import Path

OUTLIER_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = OUTLIER_ROOT / "scripts"
if str(OUTLIER_ROOT) not in sys.path:
    sys.path.insert(0, str(OUTLIER_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import analysis_audit_logger as aal  # noqa: E402
from outlier_nfl import master_reports as mr  # noqa: E402
from outlier_nfl.master_reports import (  # noqa: E402
    generate_nfl_master_reports_for_date,
    render_nfl_matchup_master_markdown,
)


def test_log_report_generation_and_format_summary(tmp_path: Path, monkeypatch) -> None:
    """Verify every generated report is logged to JSONL and exported via safe_copy."""
    fake_desktop = tmp_path / "Desktop" / "Today"
    fake_drive = tmp_path / "Drive" / "today"
    fake_betting_reports = tmp_path / "Drive" / "BETTING REPORTS"
    fake_central_log = tmp_path / "central_audit_log.jsonl"
    fake_drive.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(aal, "DESKTOP_TODAY_ROOT", fake_desktop)
    monkeypatch.setattr(aal, "DRIVE_TODAY_ROOT", fake_drive)
    monkeypatch.setattr(aal, "DRIVE_BETTING_REPORTS_ROOT", fake_betting_reports)
    monkeypatch.setattr(aal, "CENTRAL_AUDIT_LOG", fake_central_log)

    report_path = tmp_path / "reports" / "2026-11-09_BUF_at_MIN_master.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("# 2026-11-09 — BUF @ MIN Master Report\n", encoding="utf-8")

    record = aal.log_report_generation(
        sport="NFL",
        slate_date="2026-11-09",
        report_kind="matchup_master",
        report_path=report_path,
        matchup="BUF @ MIN",
        away_team="BUF",
        home_team="MIN",
        run_type="manual",
        repo="outlier",
        repo_root=tmp_path,
        picks_summary=[{"selection": "BUF ML", "market": "ML", "odds": "-172"}],
        export_to_fresh_data=True,
    )

    assert record["sport"] == "NFL"
    assert record["matchup"] == "BUF @ MIN"
    assert record["run_type"] == "manual"
    assert record["audited"] is False
    assert fake_central_log.exists()

    lines = [
        json.loads(line)
        for line in fake_central_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(lines) == 1
    assert lines[0]["away_team"] == "BUF"
    assert lines[0]["home_team"] == "MIN"

    # Check Desktop and Drive exports
    assert (
        fake_desktop / "Fresh_Data" / "NFL" / "04_Reports" / "2026-11-09_BUF_at_MIN_master.md"
    ).exists()
    assert (
        fake_drive / "Fresh_Data" / "NFL" / "04_Reports" / "2026-11-09_BUF_at_MIN_master.md"
    ).exists()
    assert (fake_desktop / "Fresh_Data" / "NFL" / "05_Audits" / "analysis_audit_log.jsonl").exists()
    # The shared BETTING REPORTS root is redirectable, so no run writes the real Drive path.
    assert (
        fake_betting_reports / "NFL" / "2026-11-09" / "2026-11-09_BUF_at_MIN_master.md"
    ).exists()
    assert not Path(r"G:\My Drive\BETTING REPORTS").exists()

    # The BETTING REPORTS copy must follow the redirected drive root, not a hardcoded
    # ``G:\My Drive\BETTING REPORTS``: that wrote to the real Drive when a caller
    # redirected the exports, and off Windows left a literal folder under the CWD.
    assert (
        fake_drive.parent / "BETTING REPORTS" / "NFL" / "2026-11-09"
        / "2026-11-09_BUF_at_MIN_master.md"
    ).exists()
    # Off Windows the hardcoded path became one literal folder name under the CWD
    # (``G:\My Drive\BETTING REPORTS``), dirtying the checkout on every test run.
    assert not [p for p in Path.cwd().iterdir() if p.name.startswith("G:")]

    summary = aal.format_deliverables_summary(
        sport="NFL",
        slate_date="2026-11-09",
        master_report_rel="reports/2026-11-09_master_daily_report.md",
        matchup_filenames=["2026-11-09_BUF_at_MIN_master.md"],
    )
    assert "Master Daily Slate Report: reports/2026-11-09_master_daily_report.md" in summary
    assert "2026-11-09_BUF_at_MIN_master.md" in summary
    assert "C:\\Users\\dasil\\OneDrive\\Desktop\\Today\\Fresh_Data\\NFL\\" in summary
    assert "G:\\My Drive\\today\\Fresh_Data\\NFL\\" in summary


def test_generate_nfl_master_reports_creates_daily_and_matchup_files(tmp_path: Path) -> None:
    """Verify NFL master report generator produces both daily and per-matchup master reports."""
    norm_dir = tmp_path / "data" / "NFL" / "normalized"
    rep_dir = tmp_path / "reports" / "NFL"
    norm_dir.mkdir(parents=True, exist_ok=True)
    games_payload = {
        "date": "2026-11-09",
        "records": [
            {
                "event_id": "evt_1",
                "matchup": "BUF @ MIN",
                "away_team": "BUF",
                "home_team": "MIN",
                "primary_spread_line": 3.5,
                "primary_total_line": 46.5,
            }
        ],
    }
    with open(norm_dir / "nfl_games_2026-11-09.json", "w", encoding="utf-8") as f:
        json.dump(games_payload, f)

    result = generate_nfl_master_reports_for_date(
        "2026-11-09",
        normalized_dir=norm_dir,
        reports_dir=rep_dir,
        run_type="scheduled",
        export_to_fresh_data=False,
        print_summary=False,
    )

    assert (rep_dir / "2026-11-09_master_daily_report.md").exists()
    assert (rep_dir / "2026-11-09_BUF_at_MIN_master.md").exists()
    assert result["matchup_filenames"] == ["2026-11-09_BUF_at_MIN_master.md"]


_GAMES_PAYLOAD = {
    "date": "2026-11-09",
    "records": [
        {
            "event_id": "evt_1",
            "matchup": "BUF @ MIN",
            "away_team": "BUF",
            "home_team": "MIN",
            "primary_spread_line": 3.5,
            "primary_total_line": 46.5,
        }
    ],
}


def _seed_normalized(tmp_path: Path) -> Path:
    norm_dir = tmp_path / "data" / "NFL" / "normalized"
    norm_dir.mkdir(parents=True, exist_ok=True)
    (norm_dir / "nfl_games_2026-11-09.json").write_text(
        json.dumps(_GAMES_PAYLOAD), encoding="utf-8"
    )
    return norm_dir


def test_env_redirected_reports_dir_still_exports_and_registers(
    tmp_path: Path, monkeypatch
) -> None:
    """A scheduled run redirected by OUTLIER_NFL_REPORTS_DIR is still a real publish.

    Regression: the Desktop/Drive export and the audit-ledger registration used to be gated on
    the reports directory being the tracked ``reports/NFL``, so pointing scheduled runs at
    ``reports/NFL_generated`` silently dropped both (and with them the nightly postgame audit's
    only record of the run).
    """
    norm_dir = _seed_normalized(tmp_path)
    out_dir = tmp_path / "reports" / "NFL_generated"
    monkeypatch.setenv("OUTLIER_NFL_REPORTS_DIR", str(out_dir))
    calls: list[dict] = []
    monkeypatch.setattr(
        aal, "log_report_generation", lambda **kwargs: calls.append(kwargs) or dict(kwargs)
    )

    generate_nfl_master_reports_for_date(
        "2026-11-09",
        normalized_dir=norm_dir,
        run_type="scheduled",
        print_summary=False,
    )

    assert (out_dir / "2026-11-09_master_daily_report.md").exists()
    assert (out_dir / "2026-11-09_BUF_at_MIN_master.md").exists()
    assert {c["report_kind"] for c in calls} == {"matchup_master", "master_daily_slate"}
    assert all(c["export_to_fresh_data"] for c in calls)


def test_caller_supplied_reports_dir_stays_out_of_the_audit_ledger(
    tmp_path: Path, monkeypatch
) -> None:
    """A caller that names its own reports_dir must not touch Desktop/Drive or the ledger."""
    norm_dir = _seed_normalized(tmp_path)
    rep_dir = tmp_path / "elsewhere" / "NFL"
    monkeypatch.delenv("OUTLIER_NFL_REPORTS_DIR", raising=False)
    calls: list[dict] = []
    monkeypatch.setattr(
        aal, "log_report_generation", lambda **kwargs: calls.append(kwargs) or dict(kwargs)
    )

    generate_nfl_master_reports_for_date(
        "2026-11-09",
        normalized_dir=norm_dir,
        reports_dir=rep_dir,
        run_type="scheduled",
        print_summary=False,
    )

    assert (rep_dir / "2026-11-09_master_daily_report.md").exists()
    assert calls == []


def _write_games_fixture(norm_dir: Path) -> None:
    norm_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "date": "2026-11-09",
        "records": [
            {
                "event_id": "evt_1",
                "matchup": "BUF @ MIN",
                "away_team": "BUF",
                "home_team": "MIN",
                "primary_spread_line": 3.5,
                "primary_total_line": 46.5,
            }
        ],
    }
    with open(norm_dir / "nfl_games_2026-11-09.json", "w", encoding="utf-8") as f:
        json.dump(payload, f)


def _isolate_audit_targets(tmp_path: Path, fake_repo: Path, monkeypatch) -> Path:
    """Point every audit/export target at tmp_path and return the central log path."""
    central = tmp_path / "central_audit_log.jsonl"
    monkeypatch.setattr(aal, "CENTRAL_AUDIT_LOG", central)
    monkeypatch.setattr(aal, "DESKTOP_TODAY_ROOT", tmp_path / "Desktop" / "Today")
    monkeypatch.setattr(aal, "DRIVE_TODAY_ROOT", tmp_path / "Drive" / "today")
    monkeypatch.setattr(aal, "DRIVE_BETTING_REPORTS_ROOT", tmp_path / "Drive" / "BETTING REPORTS")
    monkeypatch.setattr(aal, "OUTLIER_ROOT", fake_repo)
    monkeypatch.setattr(mr, "REPO_ROOT", fake_repo)
    return central


def _audit_rows(central: Path) -> list[dict]:
    if not central.exists():
        return []
    return [
        json.loads(line)
        for line in central.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_scheduled_reports_dir_override_still_registers_in_audit_log(
    tmp_path: Path, monkeypatch
) -> None:
    """A run publishing to OUTLIER_NFL_REPORTS_DIR must still register in the audit ledger.

    The scheduled NFL runners set that variable so a run never dirties the canonical
    checkout; the nightly postgame audit reads the ledger, so suppressing it there leaves
    the audit with nothing to settle.
    """
    fake_repo = tmp_path / "repo"
    norm_dir = fake_repo / "data" / "NFL" / "normalized"
    _write_games_fixture(norm_dir)
    central = _isolate_audit_targets(tmp_path, fake_repo, monkeypatch)
    generated = fake_repo / "reports" / "NFL_generated"
    monkeypatch.setenv("OUTLIER_NFL_REPORTS_DIR", str(generated))

    result = generate_nfl_master_reports_for_date(
        "2026-11-09",
        normalized_dir=norm_dir,
        reports_dir=None,
        run_type="scheduled",
        export_to_fresh_data=True,
        print_summary=False,
    )

    assert Path(result["master_daily_report"]).parent == generated
    kinds = {row["report_kind"] for row in _audit_rows(central)}
    assert kinds == {"matchup_master", "master_daily_slate"}
    # The override folder is not the canonical reports/NFL, so nothing is mirrored to
    # reports/. It is still a real publish, so it exports to Fresh_Data (see
    # test_env_redirected_reports_dir_still_exports_and_registers).
    assert not (fake_repo / "reports" / "2026-11-09_master_daily_report.md").exists()
    assert (tmp_path / "Desktop" / "Today" / "Fresh_Data" / "NFL" / "04_Reports").exists()


def test_default_reports_dir_registers_and_mirrors_to_top_level_reports(
    tmp_path: Path, monkeypatch
) -> None:
    """Unset override: reports/NFL stays canonical — ledger written and reports/ mirrored."""
    fake_repo = tmp_path / "repo"
    norm_dir = fake_repo / "data" / "NFL" / "normalized"
    _write_games_fixture(norm_dir)
    central = _isolate_audit_targets(tmp_path, fake_repo, monkeypatch)
    monkeypatch.delenv("OUTLIER_NFL_REPORTS_DIR", raising=False)

    result = generate_nfl_master_reports_for_date(
        "2026-11-09",
        normalized_dir=norm_dir,
        reports_dir=None,
        run_type="scheduled",
        export_to_fresh_data=False,
        print_summary=False,
    )

    assert Path(result["master_daily_report"]).parent == fake_repo / "reports" / "NFL"
    assert (fake_repo / "reports" / "2026-11-09_master_daily_report.md").exists()
    assert len(_audit_rows(central)) == 2


def test_sandbox_reports_dir_is_not_registered_in_audit_log(
    tmp_path: Path, monkeypatch
) -> None:
    """An explicit throwaway reports_dir must stay out of the ledger."""
    fake_repo = tmp_path / "repo"
    norm_dir = fake_repo / "data" / "NFL" / "normalized"
    _write_games_fixture(norm_dir)
    central = _isolate_audit_targets(tmp_path, fake_repo, monkeypatch)
    monkeypatch.delenv("OUTLIER_NFL_REPORTS_DIR", raising=False)
    sandbox = tmp_path / "sandbox_reports"

    generate_nfl_master_reports_for_date(
        "2026-11-09",
        normalized_dir=norm_dir,
        reports_dir=sandbox,
        run_type="manual",
        export_to_fresh_data=True,
        print_summary=False,
    )

    assert (sandbox / "2026-11-09_master_daily_report.md").exists()
    assert _audit_rows(central) == []


def test_matchup_report_team_total_fallback_gives_the_favourite_the_larger_half() -> None:
    """A derived team total must split the game total by the spread, favourite side up.

    ``home_spread`` is the home handicap and is negative when home is favoured
    (outlier_nfl/matchup.py), so home = (total - home_spread) / 2. Swapping the two halves
    hands the favourite the underdog's number and invents an edge against it.
    """
    md = render_nfl_matchup_master_markdown(
        slate_date="2026-11-09",
        script={
            "event_id": "evt_1",
            "matchup": "BUF @ MIN",
            "away_team": "BUF",
            "home_team": "MIN",
            "script_type": "COMPETITIVE",
            "home_score": 25.0,
            "away_score": 21.5,
            "home_spread": -3.5,  # MIN (home) favoured by 3.5
            "total": 46.5,
            "spread_lean": "HOME",
            "total_lean": "UNDER",
        },
        env={"event_id": "evt_1"},  # no quoted team totals: exercise the fallback
    )

    rows = {
        "MIN": next(ln for ln in md.splitlines() if "**MIN Team Total**" in ln),
        "BUF": next(ln for ln in md.splitlines() if "**BUF Team Total**" in ln),
    }
    assert "| 25.0 |" in rows["MIN"], rows["MIN"]
    assert "| 21.5 |" in rows["BUF"], rows["BUF"]
    # Projection equals the line on both sides, so neither may claim an OVER edge.
    assert "**OVER**" not in rows["MIN"], rows["MIN"]
    assert "**OVER**" not in rows["BUF"], rows["BUF"]


def test_pickem_spread_is_kept_and_its_source_is_printed() -> None:
    """A 0.0 home spread is a pick'em. It must not fall through to the env line.

    ``home_spread or primary_spread_line`` treats 0.0 as missing, so a pick'em
    plus an env spread of -6.5 renders KC -6.5 and splits a 45 total into
    19.2 / 25.8. The spread row's source cell is ``spread_source``.
    """
    md = render_nfl_matchup_master_markdown(
        slate_date="2026-11-09",
        script={
            "event_id": "evt_kc",
            "matchup": "BUF @ KC",
            "away_team": "BUF",
            "home_team": "KC",
            "home_score": 22.5,
            "away_score": 22.5,
            "home_spread": 0.0,
            "total": 45.0,
            "spread_lean": "HOME",
            "spread_source": "market",
            "home_tt_source": "default",
            "away_tt_source": "default",
        },
        env={"primary_spread_line": -6.5},
    )
    spread = next(ln for ln in md.splitlines() if "**Point Spread**" in ln)
    assert "KC +0.0" in spread, spread
    assert "KC -6.5" not in spread, spread
    assert "`market`" in spread, spread
    assert "`default`" not in spread, spread
    assert "19.2" not in md and "25.8" not in md
    kc = next(ln for ln in md.splitlines() if "**KC Team Total**" in ln)
    buf = next(ln for ln in md.splitlines() if "**BUF Team Total**" in ln)
    assert "| 22.5 |" in kc and "| 22.5 |" in buf


def test_missing_spread_still_uses_the_env_line() -> None:
    md = render_nfl_matchup_master_markdown(
        slate_date="2026-11-09",
        script={
            "away_team": "BUF",
            "home_team": "KC",
            "home_score": 22.5,
            "away_score": 22.5,
            "total": 45.0,
        },
        env={"primary_spread_line": -6.5},
    )
    spread = next(ln for ln in md.splitlines() if "**Point Spread**" in ln)
    assert "KC -6.5" in spread, spread


def test_matchup_report_prefers_quoted_team_total_lines_over_the_fallback() -> None:
    """A line quoted by the games feed wins, and the lean is read against that line."""
    md = render_nfl_matchup_master_markdown(
        slate_date="2026-11-09",
        script={
            "event_id": "evt_1",
            "matchup": "BUF @ MIN",
            "away_team": "BUF",
            "home_team": "MIN",
            "home_score": 27.0,
            "away_score": 20.0,
            "home_spread": -3.5,
            "total": 46.5,
        },
        env={"home_team_total_line": 24.5, "away_team_total_line": 22.5},
    )

    min_row = next(ln for ln in md.splitlines() if "**MIN Team Total**" in ln)
    buf_row = next(ln for ln in md.splitlines() if "**BUF Team Total**" in ln)
    assert "| 24.5 |" in min_row and "**OVER**" in min_row, min_row   # 27.0 > 24.5
    assert "| 22.5 |" in buf_row and "**UNDER**" in buf_row, buf_row  # 20.0 < 22.5


def test_upsert_keeps_history_when_the_log_cannot_be_read(tmp_path: Path, monkeypatch) -> None:
    """A transient read lock must not let the whole-file rewrite replace the ledger.

    upsert_audit_log_entry reads the log, merges, then rewrites it whole. A read that fails
    (OneDrive/AV lock, [WinError 32]) used to look like an empty log, so the rewrite dropped
    every prior entry while still reporting success.
    """
    import builtins

    log = tmp_path / "analysis_audit_log.jsonl"
    history = [
        {
            "slate_date": f"2026-11-0{i}",
            "sport": "NFL",
            "report_kind": "matchup_master",
            "matchup": "BUF @ MIN",
            "report_path": f"reports/r{i}.md",
            "sha256": "x",
        }
        for i in (1, 2, 3)
    ]
    with open(log, "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(row) + "\n" for row in history)

    real_open = builtins.open

    def flaky_open(file, mode="r", *args, **kwargs):
        if str(file) == str(log) and "r" in mode and "w" not in mode:
            raise OSError(32, "The process cannot access the file")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky_open)
    wrote = aal.upsert_audit_log_entry(
        log,
        {
            "slate_date": "2026-11-09",
            "sport": "NFL",
            "report_kind": "master_daily_slate",
            "matchup": "SLATE",
            "report_path": "reports/new.md",
            "sha256": "y",
        },
    )
    monkeypatch.undo()

    assert wrote is False, "an unreadable log must report failure, not success"
    rows = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [r["report_path"] for r in rows] == [r["report_path"] for r in history]


def test_upsert_appends_to_a_readable_log(tmp_path: Path) -> None:
    """The normal path still appends, and re-logging the same report updates in place."""
    log = tmp_path / "analysis_audit_log.jsonl"
    first = {
        "slate_date": "2026-11-09",
        "sport": "NFL",
        "report_kind": "matchup_master",
        "matchup": "BUF @ MIN",
        "report_path": "reports/a.md",
        "sha256": "x",
    }
    second = dict(first, report_kind="master_daily_slate", matchup="SLATE",
                  report_path="reports/b.md")

    assert aal.upsert_audit_log_entry(log, first) is True
    assert aal.upsert_audit_log_entry(log, second) is True
    assert aal.upsert_audit_log_entry(log, dict(first, sha256="z")) is True

    rows = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) == 2
    assert rows[0]["sha256"] == "z"


def test_record_export_receipt_is_idempotent_and_hash_verified(tmp_path: Path) -> None:
    import pytest

    src = tmp_path / "src" / "2026-12-18_report.md"
    dst = tmp_path / "Desktop" / "04_Reports" / src.name
    src.parent.mkdir(parents=True)
    dst.parent.mkdir(parents=True)
    src.write_text("# report\n", encoding="utf-8")
    dst.write_text("# report\n", encoding="utf-8")
    log = tmp_path / "audit" / "log.jsonl"
    kwargs = dict(source=src, destination=dst, sport="NCAA", slate_date="2026-12-18",
                  producer="test", log_path=log)

    aal.record_export_receipt(**kwargs)
    aal.record_export_receipt(**kwargs)  # same bytes + path: no duplicate row
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["report_kind"] == "export_receipt"
    assert rows[0]["sha256"] == aal.compute_sha256(src)

    dst.write_text("# tampered\n", encoding="utf-8")
    with pytest.raises(OSError):
        aal.record_export_receipt(**kwargs)
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1


def test_record_export_receipt_refuses_unreadable_registry(tmp_path: Path, monkeypatch) -> None:
    import pytest

    src = tmp_path / "a.md"
    dst = tmp_path / "b.md"
    src.write_text("x", encoding="utf-8")
    dst.write_text("x", encoding="utf-8")
    log = tmp_path / "log.jsonl"
    log.write_text("keep\n", encoding="utf-8")
    monkeypatch.setattr(aal, "_try_read_jsonl", lambda _p: None)
    with pytest.raises(OSError):
        aal.record_export_receipt(source=src, destination=dst, sport="NCAA",
                                  slate_date="2026-12-18", producer="t", log_path=log)
    assert log.read_text(encoding="utf-8") == "keep\n"
