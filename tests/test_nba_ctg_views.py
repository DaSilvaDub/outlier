"""Offline contracts based on the per-team hub's PLAYERS, ONOFF and LINEUPS exports."""

import json
from datetime import datetime

import pytest

from outlier_nba.ingest.ctg import ET
from outlier_nba.ingest.ctg_views import LINEUP_VIEWS, PLAYER_VIEWS, load_profiles


def _write(root, page, rows, stamp="2025-12-04", *, team="ATL"):
    folder = root / "Current_Matchups/CLEANING_THE_GLASS" / team / "CLEANINGdaGLASS"
    folder.mkdir(parents=True, exist_ok=True)
    for tab, table in rows.items():
        for row in table:
            row.setdefault(
                "ctg_source_url", f"https://cleaningtheglass.com/stats/team/1/{page}#tab-{tab}"
            )
    path = folder / f"{page.upper()}_{datetime.fromisoformat(stamp):%m_%d_%Y}.json"
    path.write_text(
        json.dumps(
            dict(
                team=team,
                team_id=1,
                page_type=page,
                scraped_at=stamp + "T12:00:00",
                season_views={"regular_season": rows},
            )
        ),
        encoding="utf8",
    )


def _player(name="Dyson Daniels"):
    return {"Player": name, "MIN": 500, "MPG": 31, "Usage #": "15.1%", "Usage %": 47}


def _lineup(name, poss, value, sg="A.Abra"):
    return {
        "PG": name,
        "SG": sg,
        "SF": "B.Bren",
        "PF": "C.Clar",
        "C": "D.Drum",
        "Poss": poss,
        "AllThree": value,
        "AllThree Rank": 77,
        "Offense Pts/Poss": value,
    }


def test_all_views_are_keyed_and_lineups_use_possession_weights(tmp_path):
    _write(tmp_path, "players", {k: [_player()] for k in PLAYER_VIEWS[:6]})
    _write(
        tmp_path, "onoff", {k: [{"Player": "Dyson Daniels", "Diff #": -2}] for k in LINEUP_VIEWS}
    )
    _write(
        tmp_path,
        "lineups",
        {
            k: [
                {"PG": "Totals", "Poss": 3000, "AllThree": 99},
                _lineup("D.Dani", 100, "20%"),
                _lineup("D.Dani", 300, "40%", "Z.Zach"),
                _lineup("D.Dani", 300, "40%", "Z.Zach"),
            ]
            for k in LINEUP_VIEWS
        },
    )
    p = load_profiles(tmp_path, "2025-12-05")["ATL"]["dyson daniels"]
    assert set(p.views) == set(PLAYER_VIEWS)
    assert len(p.views) == 15 and len(p.lineups) == 9
    assert p.views["offensive_overview"]["Usage #"] == 15.1
    assert "Usage %" not in p.views["offensive_overview"]
    assert p.lineups["offense_shooting_accuracy"]["Team FG% AllThree #"] == 35
    assert p.lineups["four_factors"]["Poss"] == 400
    assert p.lineups["four_factors"]["Offense Pts/Poss #"] == 35


def test_dates_future_stale_season_and_intraday(tmp_path):
    for stamp in ["2025-12-06", "2025-12-05", "2025-11-26", "2025-07-31"]:
        _write(tmp_path, "players", {"offensive_overview": [_player()]}, stamp)
    assert not load_profiles(tmp_path, "2025-08-01")
    assert not load_profiles(tmp_path, "2025-12-05")
    assert not load_profiles(tmp_path, "2025-12-05", as_of=datetime(2025, 12, 6, 1, tzinfo=ET))
    for hour, expected in [(11, False), (13, True)]:
        profiles = load_profiles(
            tmp_path, "2025-12-05", as_of=datetime(2025, 12, 5, hour, tzinfo=ET)
        )
        assert bool(profiles) == expected
    _write(tmp_path, "players", {"offensive_overview": [_player()]})
    assert load_profiles(tmp_path, "2025-12-05")["ATL"]["dyson daniels"].as_of == "2025-12-04"


@pytest.mark.parametrize(
    "bad",
    [
        {"ctg_source_url": "https://cleaningtheglass.com/stats/team/28/players"},
        {"ctg_team": "BOS"},
        {"ctg_season_scope": "playoffs"},
        {"ctg_scraped_at": "2025-12-06T15:00:00"},
        {"ctg_tab": "foul_drawing"},
    ],
)
def test_reject_bad_provenance(tmp_path, bad):
    _write(tmp_path, "players", {"offensive_overview": [{**_player(), **bad}]})
    assert not load_profiles(tmp_path, "2025-12-05")


def test_ambiguous_lineup_and_duplicate_player_are_omitted(tmp_path):
    _write(
        tmp_path,
        "players",
        {
            "offensive_overview": [
                _player(),
                _player("Drew Danilo"),
                _player("Al Hill"),
                _player("Al Hill Jr."),
            ]
        },
    )
    _write(tmp_path, "lineups", {"four_factors": [_lineup("D.Dani", 200, 110)]})
    team = load_profiles(tmp_path, "2025-12-05")["ATL"]
    assert set(team) == {"dyson daniels", "drew danilo"}
    assert all(not profile.lineups for profile in team.values())
