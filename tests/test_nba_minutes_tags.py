"""Post-settle CTG minutes tags: selection parsing, read-only ledger join, tagging, report."""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from outlier_nba import ctg_summary_cli
from outlier_nba.ingest import ctg_summary as cs
from outlier_nba.track import minutes_tags as mt

FIX = Path(__file__).parent / "fixtures" / "ctg_summary" / "game_summary_2026-12-06.txt"
TIP = "2026-12-07T00:30:00+00:00"  # Eastern 2026-12-06


def _summary_store(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or ":memory:")
    cs.ensure_summary_schema(conn)
    cs.import_summary(conn, cs.parse_summary(FIX.read_text(encoding="utf-8")))
    return conn


def _ledger(path: Path, rows: list[tuple[str, str, str, str, float]]) -> Path:
    """rows: (decision_id, selection, result, tip, pnl)."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE market_snapshots (snapshot_id TEXT PRIMARY KEY, sport TEXT, player_id TEXT,
            selection TEXT, event_starts_at TEXT);
        CREATE TABLE decisions (decision_id TEXT PRIMARY KEY, snapshot_id TEXT, units REAL);
        CREATE TABLE settlements (settlement_id TEXT PRIMARY KEY, decision_id TEXT,
            win_loss_push TEXT, pnl REAL);
        """
    )
    for did, selection, result, tip, pnl in rows:
        conn.execute(
            "INSERT INTO market_snapshots VALUES (?, 'NBA', 'p1', ?, ?)",
            (f"s-{did}", selection, tip),
        )
        conn.execute("INSERT INTO decisions VALUES (?, ?, 1.0)", (did, f"s-{did}"))
        conn.execute("INSERT INTO settlements VALUES (?, ?, ?, ?)", (f"x-{did}", did, result, pnl))
    conn.commit()
    conn.close()
    return path


ROWS = [
    ("d1", "Nikola Vucevic - PTS OVER 8.5", "loss", TIP, -1.0),  # low minutes
    ("d2", "Miles McBride - PTS OVER 9.5", "loss", TIP, -1.0),  # 5 fouls
    ("d3", "Ace Bailey - REB UNDER 4.5", "loss", TIP, -1.0),  # garbage-time game
    ("d4", "Jalen Brunson - PRA OVER 36.5", "win", TIP, 0.9),  # listed, no flag
    ("d5", "Some Bench Guy - PTS OVER 6.5", "win", TIP, 0.9),  # not listed
    ("d6", "Jalen Brunson - PTS OVER 25.5", "push", TIP, 0.0),
]


def test_parse_selection_handles_hyphenated_names_and_skips_non_props() -> None:
    assert mt.parse_selection("Karl-Anthony Towns - PTS OVER 20.5") == (
        "Karl-Anthony Towns", "PTS", "OVER", "20.5",
    )  # fmt: skip
    assert mt.parse_selection("NYK Team Total OVER 112.5") is None
    assert mt.parse_selection("WAS @ NYK Spread HOME -3.5") is None


def test_read_settled_props_is_read_only_and_uses_the_eastern_date(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path / "ledger.sqlite3", ROWS)
    before = hashlib.sha256(ledger.read_bytes()).hexdigest()
    props = mt.read_settled_props(ledger)
    assert hashlib.sha256(ledger.read_bytes()).hexdigest() == before
    assert len(props) == 6
    assert {p.day for p in props} == {date(2026, 12, 6)}  # 00:30Z is still 12/6 in Eastern time
    assert mt.read_settled_props(ledger, since=date(2026, 12, 7)) == []
    with pytest.raises(sqlite3.OperationalError):
        mt.read_settled_props(tmp_path / "missing.sqlite3")  # never creates a ledger


def test_tags_and_report(tmp_path: Path) -> None:
    props = mt.read_settled_props(_ledger(tmp_path / "ledger.sqlite3", ROWS))
    tagged = {t.prop.decision_id: t for t in mt.tag_props(props, _summary_store())}
    assert tagged["d1"].tags == ("low_minutes", "garbage_time")  # ORL @ CLE had 1:11 filtered
    assert tagged["d2"].tags == ("foul_trouble",)
    assert tagged["d3"].tags == ("garbage_time",)
    assert tagged["d4"].tags == () and tagged["d4"].team == "NYK"
    assert tagged["d5"].team is None
    out = mt.report(list(tagged.values()))
    assert out["settled_props"] == 6 and out["matched_to_ctg_list"] == 5
    assert out["caveat"] == mt.CAVEAT
    cells = {(c["side"], c["tag"]): c for c in out["cells"]}
    assert cells[("OVER", "low_minutes")]["loss"] == 1
    assert cells[("OVER", "listed_no_flag")]["n"] == 2  # Brunson twice: one win, one push
    assert cells[("OVER", "not_listed")]["win"] == 1
    assert {f["decision_id"] for f in out["flagged_losses"]} == {"d1", "d2", "d3"}


def test_a_name_on_two_teams_the_same_day_is_skipped_not_guessed(tmp_path: Path) -> None:
    conn = _summary_store()
    conn.execute(
        "INSERT INTO cts_player SELECT email_id, away, home, 'WAS', name, name_key, direction,"
        " minutes, pts, reb, ast, tov, stl, blk, fouls, fg2m, fg2a, fg3m, fg3a, ftm, fta,"
        " low_minutes, high_minutes, flags FROM cts_player WHERE name_key = 'jalen brunson'"
        " AND away = 'WAS'"
    )  # same name, same date, other side of the same game
    props = mt.read_settled_props(_ledger(tmp_path / "l.sqlite3", ROWS))
    tagged = {t.prop.decision_id: t for t in mt.tag_props(props, conn)}
    assert tagged["d4"].ambiguous and tagged["d4"].tags == ()
    out = mt.report(list(tagged.values()))
    assert out["ambiguous_name_skipped"] == 2
    assert not any(c["tag"] == "listed_no_flag" for c in out["cells"])


def test_cli_prints_a_report_and_refuses_protected_output(tmp_path: Path, capsys) -> None:
    store = tmp_path / "summary.sqlite3"
    _summary_store(store).close()
    ledger = _ledger(tmp_path / "ledger.sqlite3", ROWS)
    args = argparse.Namespace(store=store, ledger=ledger, since=None, out=None)
    assert ctg_summary_cli.run_summary_minutes(args) == ctg_summary_cli.EXIT_OK
    assert '"settled_props": 6' in capsys.readouterr().out
    repo = Path(ctg_summary_cli.__file__).resolve().parents[1]
    bad = argparse.Namespace(
        store=store, ledger=ledger, since=None, out=repo / "calibration" / "x.json"
    )
    assert ctg_summary_cli.run_summary_minutes(bad) == ctg_summary_cli.EXIT_REFUSED
    assert not (repo / "calibration" / "x.json").exists()
    good = argparse.Namespace(store=store, ledger=ledger, since=None, out=tmp_path / "report.json")
    assert ctg_summary_cli.run_summary_minutes(good) == ctg_summary_cli.EXIT_OK
    assert (tmp_path / "report.json").exists()
