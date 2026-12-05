"""CTG per-player stats (usage, assist %, minutes) and who absorbs a missing player's usage.

The hub's ``PLAYERS_<date>.json`` carries each player's usage %, assist %, turnover %, minutes and
games played. When a fresh absence frees usage, the active players are assumed to absorb it in
proportion to their own share of team possessions used. That is a shadow assumption, not a fitted
effect, and it changes no bet.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from outlier_nba.ingest import ctg_onoff as co
from outlier_nba.ingest import ctg_players as cp
from outlier_nba.ingest.espn_slate import InjuryNote

NOW = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
FRESH = NOW - timedelta(hours=3)
URL = "https://cleaningtheglass.com/stats/team/8/players#tab-offensive_overview"


def _row(name, pos, gp, gs, minutes, mpg, usage, ast, tov, url=URL):
    return {
        "Player": name, "Pos": pos, "GP": gp, "GS": gs, "MIN": minutes, "MPG": mpg,
        "Usage #": f"{usage}%", "AST% #": f"{ast}%", "TOV% #": f"{tov}%", "ctg_source_url": url,
    }  # fmt: skip


def _doc(rows=None, team_id=8):
    rows = rows if rows is not None else [
        _row("Nikola Jokić", "Big", 19, 19, 701, 36.9, 28.9, 38.7, 13.8),
        _row("Jamal Murray", "Point", 18, 18, 660, 36.7, 27.2, 22.4, 10.5),
        _row("Christian Braun", "Wing", 18, 18, 600, 33.3, 15.1, 11.0, 9.1),
        _row("Cam Whitmore", "Wing", 12, 0, 120, 10.0, 24.0, 5.0, 12.0),
    ]
    return {
        "team": "DEN", "team_id": team_id, "page_type": "players",
        "season_views": {"regular_season": {"offensive_overview": rows}},
    }  # fmt: skip


def _write(tmp_path, doc, name="PLAYERS_12_01_2026.json"):
    folder = tmp_path / "Current_Matchups/CLEANING_THE_GLASS/DEN/CLEANINGdaGLASS"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_rows_parse_percent_strings_and_fold_accents(tmp_path):
    rows = cp.load_players(_write(tmp_path, _doc()))

    jokic = next(r for r in rows if r.key == "nikola jokic")
    assert (jokic.pos, jokic.gp, jokic.gs, jokic.minutes, jokic.mpg) == ("Big", 19, 19, 701, 36.9)
    assert (jokic.usage, jokic.ast_pct, jokic.tov_pct) == (28.9, 38.7, 13.8)


def test_rows_scraped_from_another_team_are_rejected(tmp_path):
    other = "https://cleaningtheglass.com/stats/team/28/players#tab-offensive_overview"
    rows = [_row("Jakob Poeltl", "Big", 17, 17, 500, 29.0, 14.0, 12.0, 11.0, url=other)]

    with pytest.raises(cp.PlayersRejected, match="other than"):
        cp.load_players(_write(tmp_path, _doc(rows=rows)))


def test_an_empty_or_unreadable_file_is_rejected(tmp_path):
    with pytest.raises(cp.PlayersRejected):
        cp.load_players(_write(tmp_path, _doc(rows=[])))


def test_newest_players_file_per_team_is_found(tmp_path):
    _write(tmp_path, _doc(), name="PLAYERS_03_24_2026.json")
    new = _write(tmp_path, _doc())

    assert cp.find_players_files(tmp_path) == {"DEN": new}


def test_freed_usage_is_split_among_active_players_by_their_own_usage(tmp_path):
    rows = cp.load_players(_write(tmp_path, _doc()))

    shift = cp.usage_shift(rows, {"jamal murray": 1.0})

    assert shift.freed == pytest.approx(27.2 * 36.7 / 48)  # team possession share points
    assert [a.player for a in shift.absorbers][0] == "Nikola Jokić"  # biggest existing share
    assert all(a.player != "Jamal Murray" for a in shift.absorbers)
    gained = sum(a.team_share_gain for a in shift.absorbers)
    assert gained == pytest.approx(shift.freed)


def test_a_half_weight_absence_frees_half_the_usage(tmp_path):
    rows = cp.load_players(_write(tmp_path, _doc()))

    full = cp.usage_shift(rows, {"jamal murray": 1.0})
    half = cp.usage_shift(rows, {"jamal murray": 0.5})

    assert half.freed == pytest.approx(full.freed * 0.5)


def test_no_absences_frees_nothing(tmp_path):
    rows = cp.load_players(_write(tmp_path, _doc()))

    shift = cp.usage_shift(rows, {})

    assert shift.freed == 0 and shift.absorbers == ()


def test_absorber_usage_rises_per_minute_on_the_floor(tmp_path):
    rows = cp.load_players(_write(tmp_path, _doc()))

    shift = cp.usage_shift(rows, {"jamal murray": 1.0})

    braun = next(a for a in shift.absorbers if a.player == "Christian Braun")
    assert braun.usage_after > braun.usage_before == 15.1


def test_slate_receipt_adds_usage_shift_for_fresh_absences(tmp_path):
    onoff = {
        "team": "DEN", "team_id": 8, "page_type": "onoff",
        "season_views": {"regular_season": {"four_factors": [
            {"Player": "Jamal Murray", "MIN": 660, "Diff #": 27.7, "ctg_source_url": URL},
            {"Player": "Nikola Jokić", "MIN": 700, "Diff #": 17.1, "ctg_source_url": URL},
        ]}},
    }  # fmt: skip
    folder = tmp_path / "Current_Matchups/CLEANING_THE_GLASS/DEN/CLEANINGdaGLASS"
    _write(tmp_path, _doc())
    (folder / "ONOFF_12_01_2026.json").write_text(json.dumps(onoff), encoding="utf-8")
    notes = [InjuryNote("Jamal Murray", "Out", FRESH, "", priority=1)]

    receipt = co.slate_receipt(tmp_path, {"DEN": notes}, now=NOW, fresh_hours=36)

    usage = receipt["teams"]["DEN"]["usage_shift"]
    assert usage["freed"] > 0 and usage["absorbers"][0]["player"] == "Nikola Jokić"


def test_every_absent_player_missing_from_the_table_is_unknown(tmp_path):
    rows = cp.load_players(_write(tmp_path, _doc()))

    assert cp.usage_shift(rows, {"rookie nobody": 1.0}) is None
    known = cp.usage_shift(rows, {"jamal murray": 1.0, "rookie nobody": 1.0})
    assert known is not None and known.freed == pytest.approx(27.2 * 36.7 / 48)


def test_receipt_usage_shift_is_null_when_the_absence_is_not_in_the_table(tmp_path):
    onoff = {
        "team": "DEN", "team_id": 8, "page_type": "onoff",
        "season_views": {"regular_season": {"four_factors": [
            {"Player": "Rookie Nobody", "MIN": 200, "Diff #": 5.0, "ctg_source_url": URL},
            {"Player": "Jamal Murray", "MIN": 660, "Diff #": 27.7, "ctg_source_url": URL},
        ]}},
    }  # fmt: skip
    folder = tmp_path / "Current_Matchups/CLEANING_THE_GLASS/DEN/CLEANINGdaGLASS"
    _write(tmp_path, _doc())
    (folder / "ONOFF_12_01_2026.json").write_text(json.dumps(onoff), encoding="utf-8")
    notes = [InjuryNote("Rookie Nobody", "Out", FRESH, "", priority=1)]

    team = co.slate_receipt(tmp_path, {"DEN": notes}, now=NOW, fresh_hours=36)["teams"]["DEN"]

    assert team["net_rating_change"] is not None
    assert team["usage_shift"] is None


def test_nan_usage_is_not_stored(tmp_path):
    good = _row("Jamal Murray", "Point", 18, 18, 660, 36.7, 27.2, 22.4, 10.5)
    bad = _row("Rookie Nobody", "Wing", 12, 0, 120, 10.0, 24.0, 5.0, 12.0)
    bad["Usage #"] = "nan"

    loaded = cp.load_players(_write(tmp_path, _doc(rows=[good, bad])))

    assert [r.player for r in loaded] == ["Jamal Murray"]


def test_slate_receipt_still_works_without_a_players_file(tmp_path):
    onoff = {
        "team": "DEN", "team_id": 8, "page_type": "onoff",
        "season_views": {"regular_season": {"four_factors": [
            {"Player": "Jamal Murray", "MIN": 660, "Diff #": 27.7, "ctg_source_url": URL},
        ]}},
    }  # fmt: skip
    folder = tmp_path / "Current_Matchups/CLEANING_THE_GLASS/DEN/CLEANINGdaGLASS"
    folder.mkdir(parents=True)
    (folder / "ONOFF_12_01_2026.json").write_text(json.dumps(onoff), encoding="utf-8")
    notes = [InjuryNote("Jamal Murray", "Out", FRESH, "", priority=1)]

    team = co.slate_receipt(tmp_path, {"DEN": notes}, now=NOW, fresh_hours=36)["teams"]["DEN"]

    assert team["net_rating_change"] < 0 and team["usage_shift"] is None
