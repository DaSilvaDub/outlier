"""CTG on/off backtest on a synthetic box store (offline)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np

from outlier_nba import backtest_onoff as bt
from outlier_nba.identity import name_key
from outlier_nba.ingest import espn_players

SEASON = "2026-27"
STARS = {"p1": "Star One", "p2": "Two Guard", "p3": "Three Wing", "p4": "Four Big", "p5": "Five C"}


def _store(tmp_path: Path, games: list[dict], name: str = "boxes") -> Path:
    """games: {id, day, home, away, home_pts, away_pts, home_out, away_out} -> player_games rows."""
    db = tmp_path / f"{name}.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript(espn_players.SCHEMA)
    for g in games:
        for side, team in (("home", g["home"]), ("away", g["away"])):
            out = g.get(f"{side}_out", set())
            for pid, name in STARS.items():
                aid = f"{team}-{pid}"
                played = pid not in out
                pts = g[f"{side}_pts"] // 5 if played else None
                conn.execute(
                    "INSERT INTO player_games (game_id, athlete_id, season, season_type, start_utc,"
                    " home, away, team, name, position, starter, played, reason, minutes, pts)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (g["id"], aid, SEASON, 2, f"2026-11-{g['day']:02d}T00:00:00+00:00", g["home"],
                     g["away"], team, f"{team} {name}", "G", 1, int(played),
                     "COACH'S DECISION" if pid in g.get(f"{side}_cd", set()) else "",
                     36 if played else None, pts),
                )  # fmt: skip
    conn.commit()
    conn.close()
    return db


def _season(n_warmup: int = 6, **final: object) -> list[dict]:
    games = [
        {"id": f"w{i}", "day": i * 3 + 1, "home": "AAA", "away": "BBB", "home_pts": 100, "away_pts": 100}
        for i in range(n_warmup)
    ]
    games.append(
        {"id": "g", "day": 28, "home": "AAA", "away": "BBB", "home_pts": 100, "away_pts": 100,
         **final}  # fmt: skip
    )
    return games


def _diffs(value: float) -> dict[str, float]:
    return {name_key(f"AAA {n}"): value for n in STARS.values()} | {
        name_key(f"BBB {n}"): value for n in STARS.values()
    }


def test_team_games_carry_points_margin_and_only_players_who_played(tmp_path):
    db = _store(tmp_path, _season(home_pts=110, away_pts=95, home_out={"p5"}))

    last = [t for t in bt.load_team_games(db, SEASON) if t.game_id == "g"]
    home = next(t for t in last if t.home)

    assert (home.points, home.opp_points) == (4 * (110 // 5), 5 * (95 // 5))
    assert "AAA-p5" not in home.minutes and len(home.minutes) == 4


def test_a_recent_rotation_player_who_sits_is_absent_with_the_signed_impact(tmp_path):
    db = _store(tmp_path, _season(home_out={"p1"}))
    obs = bt.build_observations(bt.load_team_games(db, SEASON), _diffs(10.0))

    game = next(o for o in obs if o.game_id == "g")

    assert [a.athlete_id for a in game.home_absent] == ["AAA-p1"]
    absent = game.home_absent[0]
    assert absent.share == 36 / 48  # 36 minutes in every earlier game
    assert absent.impact == -10.0 * 36 / 48  # a +10 player missing hurts his team
    assert game.signal_diff == absent.impact and game.away_absent == ()


def test_a_player_with_no_on_off_row_is_counted_but_adds_no_signal(tmp_path):
    db = _store(tmp_path, _season(home_out={"p1"}))
    obs = bt.build_observations(bt.load_team_games(db, SEASON), {})

    game = next(o for o in obs if o.game_id == "g")
    result = bt.evaluate([game] * 40)

    assert game.signal_diff == 0.0 and game.n_absent == 1
    assert result["absences_without_on_off_row"] == 40


def test_a_player_out_for_weeks_is_not_fresh(tmp_path):
    games = _season(n_warmup=9)
    for g in games[4:]:
        g["home_out"] = {"p1"}  # out the last five games and tonight: outside the 3-game window
    db = _store(tmp_path, games)

    final = bt.build_observations(bt.load_team_games(db, SEASON), _diffs(10.0))[-1]

    assert final.home_absent == ()


def test_games_before_both_teams_have_history_are_not_scored(tmp_path):
    db = _store(tmp_path, _season(n_warmup=2))

    assert bt.build_observations(bt.load_team_games(db, SEASON), {}) == []


def _tg(gid: str, home: str, away: str, home_ids: list[str], away_ids: list[str]) -> list[bt.TeamGame]:
    def one(team: str, opp: str, is_home: bool, ids: list[str]) -> bt.TeamGame:
        return bt.TeamGame(
            gid, f"2026-11-{int(gid) * 3:02d}T00:00:00+00:00", team, opp, is_home, 100, 100,
            {i: 36.0 for i in ids}, {i: f"Player {i}" for i in ids},
        )  # fmt: skip

    return [one(home, away, True, home_ids), one(away, home, False, away_ids)]


def test_a_traded_player_is_not_absent_from_the_team_he_left(monkeypatch):
    monkeypatch.setattr(bt, "MIN_PRIOR_GAMES", 1)
    team_games = [
        *_tg("1", "AAA", "BBB", ["x", "a2"], ["b1"]),
        *_tg("2", "AAA", "BBB", ["x", "a2"], ["b1"]),
        *_tg("3", "CCC", "BBB", ["x", "c2"], ["b1"]),  # x now plays for CCC
        *_tg("4", "AAA", "BBB", ["a2"], ["b1"]),  # AAA without x: he left, he is not out
    ]

    obs = {o.game_id: o for o in bt.build_observations(team_games, {})}

    assert obs["4"].home_absent == ()


def test_a_games_own_score_never_changes_its_features(tmp_path):
    base = bt.build_observations(bt.load_team_games(_store(tmp_path, _season(), "a"), SEASON), {})
    changed = bt.build_observations(
        bt.load_team_games(_store(tmp_path, _season(home_pts=140, away_pts=70), "b"), SEASON), {}
    )

    assert base[-1].rating_diff == changed[-1].rating_diff
    assert base[-1].margin != changed[-1].margin


def _synthetic_obs(slope: float, n: int = 400, noise: float = 0.0) -> list[bt.GameObs]:
    rng = np.random.default_rng(7)
    out = []
    for i in range(n):
        impact = float(rng.normal(0, 2))
        absent = (bt.Absence("a", "A", 1.0, -impact),)  # impact = -value * share
        margin = 3.0 + 0.5 * 1.0 + slope * impact + float(rng.normal(0, noise))
        out.append(bt.GameObs(f"g{i}", "t", "H", "A", margin, 1.0, home_absent=absent))
    return out


def test_ols_recovers_a_known_slope_and_the_verdict_says_supported():
    result = bt.evaluate(_synthetic_obs(1.0, noise=0.5))

    assert abs(result["signal_slope"] - 1.0) < 0.05
    assert result["ci_includes_one"] and not result["ci_includes_zero"]
    assert bt.verdict(result).startswith("Supported")


def test_a_signal_with_no_effect_is_not_called_supported():
    result = bt.evaluate(_synthetic_obs(0.0, noise=8.0))

    assert result["ci_includes_zero"]
    assert not bt.verdict(result).startswith("Supported")


def test_too_few_games_gives_an_error_not_a_fit():
    result = bt.evaluate(_synthetic_obs(1.0, n=10))

    assert "error" in result and bt.verdict(result).startswith("Not enough data")


def test_run_backtest_labels_snapshot_diffs_as_leaky(tmp_path):
    db = _store(tmp_path, _season())

    prior = bt.run_backtest(db, SEASON, {}, diff_source="prior")
    snap = bt.run_backtest(db, SEASON, {}, diff_source="snapshot")

    assert prior["leaky"] is False and snap["leaky"] is True
    assert "error" in prior  # a handful of games is never fitted


def test_cli_without_a_box_store_says_how_to_build_it(tmp_path, capsys):
    from outlier_nba import cli

    code = cli.main(["onoff-backtest", "--db", str(tmp_path / "missing.sqlite3")])

    assert code == 2 and "player-boxes" in capsys.readouterr().out


def test_cli_runs_the_backtest_on_a_store_and_prints_json(tmp_path, monkeypatch, capsys):
    import json

    from outlier_nba import cli

    db = _store(tmp_path, _season())
    monkeypatch.setattr(bt, "prior_season_diffs", lambda root: {})

    code = cli.main(["onoff-backtest", "--db", str(db), "--nba-root", str(tmp_path)])

    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["diff_source"] == "prior" and out["leaky"] is False


# --- absence rules ------------------------------------------------------------------


def _final(tmp_path, rule, name="r", **final):
    db = _store(tmp_path, _season(**final), name)
    obs = bt.build_observations(bt.load_team_games(db, SEASON), _diffs(10.0), rule)
    return next(o for o in obs if o.game_id == "g")


def test_strict_ignores_a_coachs_decision_but_loose_counts_it(tmp_path):
    kwargs = {"home_out": {"p1"}, "home_cd": {"p1"}}

    assert _final(tmp_path, bt.STRICT, "s", **kwargs).home_absent == ()
    assert len(_final(tmp_path, bt.LOOSE, "l", **kwargs).home_absent) == 1


def test_strict_counts_a_player_with_no_reason_given(tmp_path):
    game = _final(tmp_path, bt.STRICT, "s", home_out={"p1"})

    assert [a.athlete_id for a in game.home_absent] == ["AAA-p1"]


def test_strict_skips_the_second_night_of_a_back_to_back(tmp_path):
    games = _season()
    games[-2]["day"] = 18  # the last warmup game, then the final game the next night
    games[-1]["day"] = 19
    games[-1]["home_out"] = {"p1"}
    team_games = bt.load_team_games(_store(tmp_path, games), SEASON)

    strict = bt.build_observations(team_games, _diffs(10.0), bt.STRICT)[-1]
    loose = bt.build_observations(team_games, _diffs(10.0), bt.LOOSE)[-1]

    assert strict.home_absent == () and len(loose.home_absent) == 1


def test_a_minutes_floor_above_the_players_average_excludes_him(tmp_path):
    team_games = bt.load_team_games(_store(tmp_path, _season(home_out={"p1"})), SEASON)
    thin = bt.AbsenceRule(min_mpg=40.0, skip_back_to_back=False, skip_coach_decision=False)

    assert bt.build_observations(team_games, _diffs(10.0), thin)[-1].home_absent == ()
    assert bt.build_observations(team_games, _diffs(10.0), bt.STRICT)[-1].home_absent != ()


def test_run_backtest_records_which_rule_was_used(tmp_path):
    db = _store(tmp_path, _season())

    assert bt.run_backtest(db, SEASON, {}, rule="loose")["absence_rule"] == "loose"
