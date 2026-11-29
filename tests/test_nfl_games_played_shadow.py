"""Shadow nflverse games-played: what a pick's base probability would be with a real game count.

Outlier ships hit rates with no game count. When a player has no usage or NGS profile (usage needs
two games and skips quarterbacks) the pipeline assumes a 17-game window, so a one-to-three game
sample of 100% is shrunk as 17 trials. The shadow records the real count and the resulting
probability beside the pick and applies nothing: the Upgrade B live trial is pre-registered on the
current scoring.
"""

import copy
import json

from outlier_nfl.best_bets import build_best_bets
from outlier_nfl.trace_capture import load_trace_inputs, save_trace_inputs
from outlier_nfl.usage import games_played_index
from tests.test_nfl_best_bets import _inputs, _prop

SEASON_ONLY = dict(l5_hit_rate=None, l10_hit_rate=None, l20_hit_rate=None, season_hit_rate=1.0)


def _row(name, week, season_type="REG", pid=None):
    return {"player_display_name": name, "player_id": pid or name, "week": str(week),
            "season_type": season_type, "season": "2026", "position": "QB"}


def test_index_counts_distinct_regular_season_weeks_before_the_cutoff():
    rows = [
        _row("Anthony Richardson Sr.", 8), _row("Anthony Richardson Sr.", 11),
        _row("Anthony Richardson Sr.", 11),  # duplicated player-week counts once
        _row("Anthony Richardson Sr.", 13),  # at/after the cutoff
        _row("Anthony Richardson Sr.", 5, season_type="POST"),
        _row("DJ Uiagalelei", 9),
    ]

    index = games_played_index(rows, before_week=13)

    assert index["anthony richardson"] == 2
    assert index["dj uiagalelei"] == 1  # one game counts: usage would have dropped him


def test_index_keys_match_best_bets_name_keys():
    index = games_played_index([_row("A.J. Brown", 1)], before_week=5)

    assert index == {"aj brown": 1}


def _pick(payload):
    return next(p for p in payload["picks"] if p["position"] == "OVER")


def _inputs_no_usage(**kw):
    return _inputs(props=[_prop("OVER", **SEASON_ONLY)], usage_players=[], external_metrics=[],
                   scripts=[], **kw)


def test_shadow_records_the_real_game_count_and_the_would_be_base_p():
    payload = build_best_bets(_inputs_no_usage(games_index={"aj brown": 2}))
    shadow = _pick(payload)["shadow"]["games_played"]

    assert shadow["status"] == "OK" and shadow["applied"] is False
    assert shadow["games_played"] == 2 and shadow["source"] == "nflverse"
    assert shadow["would_base_p"] < shadow["base_p"]
    assert shadow["base_p"] == _pick(payload)["base_p"]


def test_a_game_count_already_applied_from_usage_is_marked_known_with_no_change():
    usage = [{"player": "A.J. Brown", "team": "PHI", "games": 3, "target_share": 0.27,
              "carry_share": 0.0, "targets_pg": 9.0, "carries_pg": 0.0}]
    payload = build_best_bets(_inputs(props=[_prop("OVER", **SEASON_ONLY)],
                                      usage_players=usage, games_index={"aj brown": 3}))
    shadow = _pick(payload)["shadow"]["games_played"]

    assert shadow["status"] == "KNOWN"
    assert shadow["would_base_p"] == shadow["base_p"]


def test_without_an_index_the_shadow_is_missing():
    shadow = _pick(build_best_bets(_inputs_no_usage()))["shadow"]["games_played"]

    assert shadow["status"] == "MISSING" and shadow["would_base_p"] is None
    assert shadow["applied"] is False


def test_a_player_absent_from_the_index_has_zero_games_and_no_invented_probability():
    shadow = _pick(build_best_bets(_inputs_no_usage(games_index={"someone else": 5}))
                   )["shadow"]["games_played"]

    assert shadow["status"] == "OK" and shadow["games_played"] == 0
    assert shadow["would_base_p"] is None


def _without_shadow(payload):
    stripped = copy.deepcopy(payload)
    for pick in stripped["picks"]:
        pick.pop("shadow", None)
    stripped["audit"].pop("games_played_shadow", None)
    return json.dumps(stripped, sort_keys=True, default=str)


def test_picks_are_identical_with_the_index_present_absent_or_empty():
    absent = build_best_bets(_inputs_no_usage())
    present = build_best_bets(_inputs_no_usage(games_index={"aj brown": 1}))
    empty = build_best_bets(_inputs_no_usage(games_index={}))

    assert _without_shadow(present) == _without_shadow(absent)
    assert _without_shadow(empty) == _without_shadow(absent)


def test_audit_counts_statuses_and_how_many_would_move():
    payload = build_best_bets(_inputs_no_usage(games_index={"aj brown": 2}))

    audit = payload["audit"]["games_played_shadow"]
    assert audit["loaded"] is True and audit["players_indexed"] == 1
    assert audit["status_counts"] == {"OK": 1}
    assert audit["would_move_gt_5pts"] == 1


def test_capture_round_trips_the_index_and_older_captures_load_as_none(tmp_path):
    inputs = _inputs_no_usage(games_index={"aj brown": 2})
    loaded, _ = load_trace_inputs(save_trace_inputs(tmp_path / "a.json.gz", inputs))
    older, _ = load_trace_inputs(save_trace_inputs(tmp_path / "b.json.gz", _inputs_no_usage()))

    assert loaded.games_index == {"aj brown": 2}
    assert older.games_index is None
