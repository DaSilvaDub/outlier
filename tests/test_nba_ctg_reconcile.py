"""CTG game logs -> ESPN game reconciliation (offline, synthetic rows)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from outlier_nba.ingest.ctg import CTGGame
from outlier_nba.ingest.ctg_reconcile import MIN_MATCH_SHARE, reconcile
from outlier_nba.ingest.espn import GameRow


def _espn(gid: str, day: int, home: str, away: str, hp: int, ap: int) -> GameRow:
    return GameRow(
        game_id=gid, season="2026-27", season_type=2,
        start_utc=datetime(2026, 11, day, 0, 30, tzinfo=UTC),  # evening ET of day - 1
        home=home, away=away, home_pts=hp, away_pts=ap, periods=4, ot_periods=0,
        neutral=False, attendance=1, note="",
    )  # fmt: skip


def _ctg(day: int, team: str, opp: str, venue: str | None, tp: int, op: int,
         off: float | None, de: float | None) -> CTGGame:  # fmt: skip
    return CTGGame(
        season="2026-27", season_type="regular", game_date=date(2026, 11, day), team=team,
        opp=opp, venue=venue, team_pts=tp, opp_pts=op, off_pp100=off, def_pp100=de, metrics={},
    )  # fmt: skip


def test_matches_on_date_teams_and_scores_and_orients_from_espn() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    logs = [
        _ctg(3, "BOS", "NYK", "home", 110, 100, 115.0, 104.0),
        _ctg(3, "NYK", "BOS", "away", 100, 110, 104.1, 115.0),
    ]
    out = reconcile(logs, espn)
    assert out.alt_eff == {"e1": (pytest.approx(115.0), pytest.approx(104.1))}
    assert out.counts["matched"] == 1 and out.counts["cross_check_fail"] == 0


def test_orientation_ignores_a_wrong_ctg_venue_marker() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    # neutral-site style mislabel: CTG says BOS was away; ESPN says home
    out = reconcile([_ctg(3, "BOS", "NYK", "away", 110, 100, 115.0, 104.0)], espn)
    assert out.alt_eff == {"e1": (pytest.approx(115.0), pytest.approx(104.0))}


def test_single_log_fills_the_other_side_from_its_defense() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    out = reconcile([_ctg(3, "NYK", "BOS", "away", 100, 110, 104.0, 115.0)], espn)
    assert out.alt_eff == {"e1": (pytest.approx(115.0), pytest.approx(104.0))}


def test_score_mismatch_is_counted_not_joined() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    out = reconcile([_ctg(3, "BOS", "NYK", "home", 111, 100, 115.0, 104.0)], espn)
    assert out.alt_eff == {} and out.counts["score_mismatch"] == 1


def test_unknown_game_is_unmatched() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    out = reconcile([_ctg(3, "BOS", "MIA", "home", 110, 100, 115.0, 104.0)], espn)
    assert out.alt_eff == {} and out.counts["unmatched"] == 1


def test_disagreeing_team_logs_fail_the_cross_check() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    logs = [
        _ctg(3, "BOS", "NYK", "home", 110, 100, 115.0, 104.0),
        _ctg(3, "NYK", "BOS", "away", 100, 110, 104.0, 117.0),
    ]
    out = reconcile(logs, espn)
    assert out.alt_eff == {} and out.counts["cross_check_fail"] == 1


def test_incomplete_rows_are_counted_and_skipped() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    out = reconcile([_ctg(3, "BOS", "NYK", "home", 110, 100, None, 104.0)], espn)
    assert out.alt_eff == {} and out.counts["incomplete"] == 1


def test_date_tolerance_is_one_day() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]  # ET date Nov 3
    near = reconcile([_ctg(4, "BOS", "NYK", "home", 110, 100, 115.0, 104.0)], espn)
    far = reconcile([_ctg(6, "BOS", "NYK", "home", 110, 100, 115.0, 104.0)], espn)
    assert "e1" in near.alt_eff and far.alt_eff == {}


def test_low_match_share_team_is_flagged_and_excluded() -> None:
    # A file claiming BOS whose rows are really another team's: only 1 of 4 rows matches ESPN.
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    espn += [_espn(f"x{i}", 5 + i, "MIA", "ORL", 100, 90) for i in range(3)]
    logs = [_ctg(3, "BOS", "NYK", "home", 110, 100, 115.0, 104.0)]
    logs += [_ctg(4 + i, "BOS", "CHI", "home", 99, 98, 110.0, 109.0) for i in range(3)]
    out = reconcile(logs, espn)
    assert out.team_share["BOS"] == pytest.approx(0.25)
    assert out.team_share["BOS"] < MIN_MATCH_SHARE
    assert out.flagged_teams == frozenset({"BOS"})
    assert out.alt_eff == {}  # even the one matching row is withheld
    assert out.counts["excluded_flagged"] == 4


def test_healthy_team_is_not_flagged() -> None:
    espn = [_espn("e1", 4, "BOS", "NYK", 110, 100)]
    out = reconcile([_ctg(3, "BOS", "NYK", "home", 110, 100, 115.0, 104.0)], espn)
    assert out.team_share["BOS"] == 1.0 and out.flagged_teams == frozenset()
