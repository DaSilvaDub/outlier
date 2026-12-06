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
from outlier_nfl.master_reports import generate_nfl_master_reports_for_date  # noqa: E402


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
