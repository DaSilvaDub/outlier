"""Unit tests for the lineup & minutes-redistribution injury model (F10 integration)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from outlier_nba.ingest.espn_slate import InjuryNote
from outlier_nba.lineup_injury_model import augment_ctg_impact_with_lineups


def _make_boxes_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE player_games ("
        "game_id TEXT, athlete_id TEXT, season TEXT, season_type TEXT, start_utc TEXT, "
        "home TEXT, away TEXT, team TEXT, name TEXT, position TEXT, starter INTEGER, "
        "played INTEGER, reason TEXT, minutes REAL, pts INTEGER, fgm INTEGER, fga INTEGER, "
        "fg3m INTEGER, fg3a INTEGER, ftm INTEGER, fta INTEGER, reb INTEGER, ast INTEGER, "
        "tov INTEGER, stl INTEGER, blk INTEGER, oreb INTEGER, dreb INTEGER, pf INTEGER, plus_minus INTEGER)"
    )
    for i in range(10):
        day = f"2026-12-{12 - i:02d}T00:00:00+00:00"
        conn.execute(
            "INSERT INTO player_games VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"g{i}", "1", "2026-27", "reg", day, "ORL", "CLE", "ORL", "Paolo Banchero", "PF", 1, 1, "", 35.0, 24, 9, 18, 2, 5, 4, 5, 7, 5, 2, 1, 1, 1, 6, 2, 8),
        )
    conn.commit()
    conn.close()


def test_augment_ctg_impact_models_starters_and_boxes_but_keeps_unknowns_unmodeled(tmp_path: Path) -> None:
    db_path = tmp_path / "boxes.sqlite3"
    _make_boxes_db(db_path)

    lu_path = tmp_path / "nba_lineups_2026-12-16.json"
    lu_path.write_text(
        json.dumps({"date": "2026-12-16", "games": [{"lineups": {"ORL": {"PG": {"player": "Jalen Suggs"}}}}]}),
        encoding="utf-8",
    )

    now = datetime(2026, 12, 16, 16, 0, tzinfo=timezone.utc)
    injuries = {
        "ORL": [
            InjuryNote(player="Paolo Banchero", status="Out", note="Groin", reported=now, priority=1),
            InjuryNote(player="Jalen Suggs", status="Questionable", note="Knee", reported=now, priority=2),
            InjuryNote(player="Mystery Rookie", status="Out", note="Ankle", reported=now, priority=1),
        ]
    }
    ctg_base = {"source": "ctg_onoff_shadow", "teams": {"ORL": {"net_rating_change": 0.0, "players": []}}}

    out = augment_ctg_impact_with_lineups(
        ctg_base, injuries, day="2026-12-16", lineups_path=lu_path, player_boxes_db=db_path
    )
    orl = out["teams"]["ORL"]
    by_name = {p["player"]: p for p in orl["players"]}

    assert "Paolo Banchero" in by_name
    assert by_name["Paolo Banchero"]["source"] == "lineup_minutes_model"
    assert by_name["Paolo Banchero"]["net_rating_delta"] < 0
    assert orl["net_rating_change"] < 0

    assert "Jalen Suggs" in by_name
    assert by_name["Jalen Suggs"]["source"] == "lineup_projected_starter"
    assert by_name["Jalen Suggs"]["net_rating_delta"] == 0.0

    # Mystery Rookie has no box-score history and is not in lineups -> stays unmodeled for F10
    assert "Mystery Rookie" not in by_name
    # Paolo Banchero averages 5.0 apg >= 4.5 and 35.0 min >= 24.0 -> negative pace_delta applied
    assert orl["pace_delta"] < 0.0
    assert by_name["Paolo Banchero"]["pace_delta"] < 0.0
