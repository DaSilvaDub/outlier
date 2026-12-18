from types import SimpleNamespace as NS

import pytest

from outlier_nba.player_model import project, render_players


def slate(pace=100, notes=()):
    game = NS(
        home="ATL",
        away="BOS",
        started=False,
        event_id="1",
        injuries_home=notes,
        injuries_away=(),
        poss=pace,
    )
    return NS(day="2026-12-05", projections=[game])


def logs(i=0):
    return [
        NS(
            name=f"A Player{i}",
            player_id=str(i),
            team="ATL",
            game_id=str(d),
            game_date=f"2026-12-0{d}",
            minutes=30,
            possessions=100,
            pts=10 * d + i,
            reb=5,
            ast=2,
            fg3m=d,
        )
        for d in range(1, 5)
    ]


def profile(i):
    return NS(
        player=NS(mpg=20, usage=25),
        as_of="2026-12-04",
        views={"shooting": {"metric": i}},
        lineups={"transition": {"pace": i * i}},
    )


def test_moments_asof_and_pace():
    games = logs()
    future = NS(**{**vars(games[0]), "game_date": "2026-12-05", "pts": 200})
    report = project(slate(), games + [future, games[-1]], {})
    row = report["rows"][0]
    assert row["games"] == 4
    assert row["stats"]["PTS"]["mean"] == 25
    assert row["stats"]["PTS"]["variance"] == pytest.approx(25 * 505 / 80)
    assert row["stats"]["3PM"]["mean"] == 2.5
    assert row["stats"]["PRA"]["mean"] == pytest.approx(32.0)
    assert row["stats"]["PR"]["mean"] == pytest.approx(30.0)
    assert row["stats"]["PA"]["mean"] == pytest.approx(27.0)
    assert project(slate(110), games, {})["rows"][0]["stats"]["REB"]["mean"] == 5.5
    rendered = "\n".join(render_players(report))
    assert "research only" in rendered
    assert "| PTS | REB | AST | 3PM | PRA | PR | PA |" in rendered


def test_ineligible():
    assert not project(slate(), logs()[:2], {})["rows"]
    assert not project(slate(notes=[NS(player="A Player0", status="Out")]), logs(), {})["rows"]
    other = NS(**{**vars(logs()[0]), "player_id": "other"})
    assert not project(slate(), logs() + [other], {})["rows"]
    started = slate()
    started.projections[0].started = True
    assert not project(started, logs(), {})["rows"]


def test_role_and_lineup_prior():
    profiles = {"ATL": {f"a player{i}": profile(i) for i in range(15)}}
    row = project(slate(), logs(), profiles)["rows"][0]
    assert row["minutes"] == 26.5
    assert row["method"] == "role"
    assert row["stats"]["PTS"]["mean"] == pytest.approx(25 * 26.5 / 30 * 1.025, abs=0.0001)
    games = [g for i in range(15) for g in logs(i)]
    report = project(slate(), games, profiles)
    assert len(report["rows"]) == 15
    assert report["rows"][0]["method"] == "ridge"
    assert set(report["ridge_features"]) == {"player.shooting.metric", "lineup.transition.pace"}
    profiles["ATL"]["a player0"].lineups["transition"]["pace"] = 200
    assert project(slate(), games, profiles)["rows"][0]["stats"] != report["rows"][0]["stats"]


def test_l5_team_trends_and_alt_combo_floors():
    # 8 games: first 3 low-scoring (10 pts), last 5 high-scoring (25 pts) -> scoring surge +15.0 PPG L5
    hist = [
        NS(
            name="Star Guard",
            player_id="sg1",
            team="ATL",
            game_id=f"g{d}",
            game_date=f"2026-11-{10 + d:02d}",
            minutes=32.0,
            possessions=95.0,
            pts=10 if d <= 3 else 25,
            reb=5,
            ast=6,
            fg3m=2,
        )
        for d in range(1, 9)
    ]
    report = project(slate(pace=102.0), hist, {})
    rendered = "\n".join(render_players(report))
    assert "## Past 5 Games & CTG Assessment (Team & Player Trends)" in rendered
    assert "## Top-Usage Players — Last 5 Games & Safe Alt Combo Floors" in rendered
    assert "scoring surge" in rendered
    assert "Pace shift" in rendered
    assert "5/5 L5" in rendered


def test_alt_combo_floor_hit_rate_counts_games_that_clear_the_printed_line():
    """A 0-production game cannot be counted as clearing the clamped 0.5 line."""
    from outlier_nba.player_model import _l5_player_stats

    def game(pts, reb, ast):
        return NS(pts=pts, reb=reb, ast=ast, minutes=20.0, fg3m=0)

    stats = {"PTS": {"mean": 11.0}, "REB": {"mean": 3.0}, "AST": {"mean": 2.0}}
    # Every combo bottoms out at 0, so each candidate line falls below 0.5 and the
    # printed line is clamped up to 0.5 -- which the 0-production game does not clear.
    history = [game(0, 0, 0), game(12, 3, 2), game(14, 4, 3), game(10, 2, 1), game(11, 3, 2)]
    assert _l5_player_stats(history, stats)["safest_combo"] == "PRA 0.5+ (4/5 L5)"

    # Unclamped line sits below every L5 observation, so the label stays n/n.
    steady = [game(20, 5, 6), game(21, 5, 6), game(22, 6, 5), game(25, 5, 6), game(23, 6, 5)]
    assert _l5_player_stats(steady, stats)["safest_combo"].endswith("(5/5 L5)")

    # history[-5:] of a 3-game sample is the whole sample; the label uses that count.
    short = [game(20, 5, 6), game(21, 5, 6), game(22, 6, 5)]
    assert _l5_player_stats(short, stats)["safest_combo"].endswith("(3/3 L3)")
