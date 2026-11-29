"""CTG A/B comparison: arms agree with ``run_backtest``; windows and rules behave (offline)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from outlier_nba.ratings.model import TeamParams
from outlier_nba.track import backtest as bt
from outlier_nba.track import ctg_ab
from tests.nba_synth import make_league, make_season

PARAMS = TeamParams(lam=20.0, tau=1e6, carry=0.5)
SEASONS = [
    ("2016-17", datetime(2016, 10, 25, tzinfo=UTC)),
    ("2017-18", datetime(2017, 10, 17, tzinfo=UTC)),
    ("2018-19", datetime(2018, 10, 16, tzinfo=UTC)),
]


def _games():
    league = make_league(seed=21, spread=3.5)
    out = []
    for k, (label, start) in enumerate(SEASONS):
        out += make_season(league, label, start, games_per_team=30, seed=30 + k)
    return out


def _alt(games):
    return {g.game_id: (g.home_pts * 1.1, g.away_pts * 1.1) for g in games[::2]}


@pytest.fixture(scope="module")
def result():
    games = _games()
    return ctg_ab.run_ab(
        games, _alt(games), first_scored="2018-19", last_scored="2018-19",
        tune_season="2017-18", tune=False, n_draws=200, start_params=PARAMS, reps=100,
    )  # fmt: skip


def test_espn_arm_matches_run_backtest(result) -> None:
    games = _games()
    base = bt.run_backtest(
        games, first_scored="2018-19", last_scored="2018-19", tune_season="2017-18",
        n_draws=200, start_params=PARAMS, tune_params=False,
    )  # fmt: skip
    ref = base["groups"]["all_scored"]["models"]["sim"]["log_loss"]
    assert result["windows"]["all_scored"]["espn"]["log_loss"] == pytest.approx(ref)


def test_covered_window_is_a_subset_of_the_scored_games(result) -> None:
    w = result["windows"]
    assert 0 < w["ctg_covered"]["n"] < w["all_scored"]["n"]
    assert w["regular_season"]["n"] <= w["all_scored"]["n"]


def test_paired_gain_is_reported_for_games_and_dates(result) -> None:
    win = result["windows"]["all_scored"]
    for key in ("paired_log_loss_gain_games", "paired_log_loss_gain_dates"):
        lo, hi = win[key]["ci"]
        assert lo <= win[key]["mean"] <= hi
    assert win["paired_log_loss_gain_dates"]["groups"] < win["n"]


def test_decide_applies_the_pre_registered_thresholds() -> None:
    def win(lo, ece_c, total_bias, total_mae_c=15.0):
        return {
            "espn": {"margin_mae": 11.0, "total_mae": 15.0, "ece": 0.04},
            "ctg": {
                "margin_mae": 11.0, "total_mae": total_mae_c, "ece": ece_c, "total_bias": total_bias,
            },
            "paired_log_loss_gain_games": {"ci": (lo, 1.0)},
            "paired_log_loss_gain_dates": {"ci": (lo, 1.0)},
        }  # fmt: skip

    assert ctg_ab.decide(win(0.001, 0.04, 0.2)) == {
        "rule1_log_loss": True, "rule2_mae_and_bias": True, "rule4_ece": True,
    }  # fmt: skip
    bad = ctg_ab.decide(win(-0.0001, 0.05, 0.9, total_mae_c=15.2))
    assert bad == {"rule1_log_loss": False, "rule2_mae_and_bias": False, "rule4_ece": False}
