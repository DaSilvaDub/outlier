"""Postgame grading: one Eastern-date grader, and an unknown market is not staked."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SLATE = ROOT / "scripts" / "audit_nba_slate_leans.py"
CARD = ROOT / "scripts" / "audit_nba_bet_card.py"
SHADOW = ROOT / "scripts" / "run_nba_shadow.ps1"
POSTGAME = ROOT / "scripts" / "run_nba_postgame_matchup.ps1"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _store(path: Path, rows: list[tuple]) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE games (game_id TEXT, start_utc TEXT, home TEXT, away TEXT, "
        "home_pts INT, away_pts INT)"
    )
    conn.executemany(
        "INSERT INTO games (game_id, start_utc, home, away, home_pts, away_pts) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()


def _bet(market: str, units: float, line: float) -> dict:
    return {
        "game": "LAL@BOS",
        "event_id": "slate-not-in-store",
        "market": market,
        "side": "OVER",
        "line": line,
        "odds": -110,
        "units": units,
        "team": "BOS" if market == "HOME_TOTAL" else "LAL" if market == "AWAY_TOTAL" else "",
    }


def test_later_final_does_not_grade_the_slate_and_unknown_is_not_staked(monkeypatch, tmp_path):
    """ESPN down: a Dec 13 LAL@BOS total must not settle on the Dec 20 final."""
    slate = _load(SLATE, "audit_nba_slate_leans_under_test")
    monkeypatch.setattr(slate, "_fetch_espn_finals", lambda day: ({}, {}))
    day = "2026-12-13"
    store = tmp_path / "nba_games.sqlite3"
    # Dec 20 is inserted first, so a query with no date cap and no ORDER BY
    # returns that final first and the matchup key keeps it.
    _store(
        store,
        [
            ("g20", "2026-12-21T00:30:00+00:00", "BOS", "LAL", 130, 100),
            ("g13", "2026-12-14T00:30:00+00:00", "BOS", "LAL", 110, 90),
        ],
    )
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / f"nba_master_{day}_1200ET.json").write_text(
        json.dumps(
            {
                "candidates": [
                    _bet("TOTAL", 1.0, 220.5),
                    _bet("HOME_TOTAL", 1.0, 105.5),
                    _bet("AWAY_TOTAL", 1.0, 95.5),
                    _bet("PLAYER_PTS", 2.0, 20.5),
                ],
                "board": [],
            }
        ),
        encoding="utf-8",
    )
    res = slate.audit_day(day, reports, store)
    by_market = {b["market"]: b for b in res["bets"]}
    # Dec 13 final is LAL 90, BOS 110 (total 200). Dec 20 is LAL 100, BOS 130 (total 230).
    assert by_market["TOTAL"]["final_score"] == "LAL 90 - BOS 110"
    assert by_market["TOTAL"]["result"] == "LOSS"
    assert by_market["HOME_TOTAL"]["result"] == "WIN"
    assert by_market["AWAY_TOTAL"]["result"] == "LOSS"
    assert by_market["PLAYER_PTS"]["result"] == "UNKNOWN"
    assert res["staked_final_u"] == 3.0


def test_shared_grader_marks_an_unscored_market_unknown():
    card = _load(CARD, "audit_nba_bet_card_under_test")
    score = {"home_pts": 110, "away_pts": 90}
    unknown = {"market": "PLAYER_PTS", "side": "OVER", "line": 20.5, "odds": -110, "units": 2.0}
    assert card._grade_pick(unknown, score) == ("UNKNOWN", 0.0)
    home = {"market": "HOME_TOTAL", "side": "OVER", "line": 105.5, "odds": -110, "units": 1.0}
    away = {"market": "AWAY_TOTAL", "side": "OVER", "line": 95.5, "odds": -110, "units": 1.0}
    assert card._grade_pick(home, score)[0] == "WIN"
    assert card._grade_pick(away, score)[0] == "LOSS"


def test_settle_refreshes_the_durable_store_instead_of_a_full_season_backfill():
    settle = SHADOW.read_text(encoding="utf-8").split('elseif ($Mode -eq "settle")', 1)[1]
    assert '"--stage", "all"' not in settle
    assert "--store" in settle
    assert "--cache-dir" in settle
    assert "espn_cache" in settle


def test_postgame_task_uses_the_eastern_date_and_the_capture_ledger():
    text = POSTGAME.read_text(encoding="utf-8")
    assert "nba_trial_ledger.sqlite3" not in text
    assert "ledger\\feedback.sqlite3" in text
    assert 'Get-Date -Format "yyyy-MM-dd"' not in text
    assert 'ZoneInfo("America/New_York")' in SLATE.read_text(encoding="utf-8")


def test_before_0600_et_the_postgame_default_is_yesterdays_slate(monkeypatch, tmp_path, capsys):
    """01:00 ET on Dec 15 must audit the Dec 14 slate. Tip 2026-12-15T03:30Z is still Dec 14."""
    slate = _load(SLATE, "audit_nba_slate_leans_date")
    held = {"at": datetime(2026, 12, 15, 6, 0, tzinfo=UTC)}

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            base = held["at"]
            return base.astimezone(tz) if tz is not None else base

    monkeypatch.setattr(slate, "datetime", Frozen)

    def slate_day(at: datetime) -> str:
        held["at"] = at
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "audit_nba_slate_leans.py",
                "--reports-dir",
                str(tmp_path),
                "--store",
                str(tmp_path / "missing.sqlite3"),
            ],
        )
        assert slate.main() == 0
        return json.loads(capsys.readouterr().out)["day"]

    # 2026-12-15 06:00Z is 01:00 ET. Today is Dec 15; the slate is still Dec 14.
    assert slate_day(datetime(2026, 12, 15, 6, 0, tzinfo=UTC)) == "2026-12-14"
    # 15:00 ET is the start of the same task. That run stays on today's slate.
    assert slate_day(datetime(2026, 12, 14, 20, 0, tzinfo=UTC)) == "2026-12-14"
    # 06:00 ET is the bet-card handoff. From there the postgame default is today.
    assert slate_day(datetime(2026, 12, 15, 11, 0, tzinfo=UTC)) == "2026-12-15"


def test_postgame_runner_does_not_stamp_todays_eastern_date():
    """The only caller must not pass today's date; the audit default owns the 06:00 cutoff."""
    text = POSTGAME.read_text(encoding="utf-8")
    assert 'ToString("yyyy-MM-dd")' not in text
    assert '"--date"' in text


def test_missing_price_is_unknown_not_a_minus_110_win(tmp_path):
    card = _load(CARD, "audit_nba_bet_card_missing_price")
    score = {"home_pts": 110, "away_pts": 90}
    home_win = {"market": "ML", "side": "HOME", "line": None, "units": 1.0, "game": "LAL@BOS"}
    assert card._grade_pick({**home_win, "odds": -110}, score) == ("WIN", 0.909)
    assert card._grade_pick({**home_win, "odds": None}, score) == ("UNKNOWN", 0.0)
    assert card._grade_pick({**home_win, "odds": ""}, score) == ("UNKNOWN", 0.0)
    assert card._grade_pick(home_win, score) == ("UNKNOWN", 0.0)

    day = "2026-12-14"
    store = tmp_path / "nba_games.sqlite3"
    _store(store, [("g14", "2026-12-15T03:30:00+00:00", "BOS", "LAL", 110, 90)])
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / f"nba_master_{day}_1200ET.json").write_text(
        json.dumps({"candidates": [{**home_win, "odds": None}, {**home_win, "odds": -110}]}),
        encoding="utf-8",
    )
    audited = card.run_audit(day, reports, store, reports)
    assert audited["pnl_u"] == 0.909
    card_md = Path(audited["report"]).read_text(encoding="utf-8")
    assert "**UNKNOWN**" in card_md
    assert card_md.count("**WIN**") == 1


def test_priced_less_win_adds_no_stake(monkeypatch, tmp_path):
    slate = _load(SLATE, "audit_nba_slate_leans_unpriced")
    monkeypatch.setattr(slate, "_fetch_espn_finals", lambda day: ({}, {}))
    day = "2026-12-14"
    store = tmp_path / "nba_games.sqlite3"
    _store(store, [("g14", "2026-12-15T03:30:00+00:00", "BOS", "LAL", 110, 90)])
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / f"nba_master_{day}_1200ET.json").write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "game": "LAL@BOS",
                        "event_id": "slate-not-in-store",
                        "market": "ML",
                        "side": "HOME",
                        "line": None,
                        "units": 1.0,
                    }
                ],
                "board": [],
            }
        ),
        encoding="utf-8",
    )
    res = slate.audit_day(day, reports, store)
    bet = res["bets"][0]
    assert bet["result"] == "UNKNOWN"
    assert bet["pnl_units"] == 0.0
    assert res["staked_final_u"] == 0.0
    report = (reports / f"NBA_Postgame_Audit_{day}.md").read_text(encoding="utf-8")
    assert "**UNKNOWN**" in report
    assert "0.91" not in report
