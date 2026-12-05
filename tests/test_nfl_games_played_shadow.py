"""nflverse games-played: the real game count behind a hit rate, applied by a gate.

Outlier ships hit rates with no game count. When a player has no usage or NGS profile (usage needs
two games and skips quarterbacks) the pipeline used to assume a 17-game window, so a one-to-three
game sample of 100% was shrunk as 17 trials. Gate ``nflverse_games_played`` (on by default,
recorded decision 2026-11-29) uses the real count instead; with the gate off, or with
``GateConfig.legacy()``, the count is recorded in the shadow but not applied.
"""

import copy
import json

from outlier_nfl.best_bets import UPGRADE_B_GATES, GateConfig, build_best_bets
from outlier_nfl.trace_capture import load_trace_inputs, save_trace_inputs
from outlier_nfl.usage import games_played_index
from tests.test_nfl_best_bets import _inputs, _prop

GATE = "nflverse_games_played"
GATE_OFF = GateConfig(disabled=frozenset({GATE}))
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


def test_the_real_game_count_is_applied_by_default_and_the_old_value_is_kept_for_audit():
    with_count = _pick(build_best_bets(_inputs_no_usage(games_index={"aj brown": 2})))
    without = _pick(build_best_bets(_inputs_no_usage()))
    shadow = with_count["shadow"]["games_played"]

    assert shadow["status"] == "APPLIED" and shadow["applied"] is True
    assert shadow["games_played"] == 2 and shadow["source"] == "nflverse"
    assert with_count["base_p"] < without["base_p"]
    assert shadow["base_p"] == with_count["base_p"] == shadow["would_base_p"]
    assert shadow["prior_base_p"] == without["base_p"]
    hist = with_count["pillars"]["historical"]["evidence"]
    assert hist["games_played_effective"] == 2 and hist["games_played_source"] == "nflverse"


def test_with_the_gate_off_the_count_is_recorded_but_not_applied():
    off = _pick(build_best_bets(_inputs_no_usage(games_index={"aj brown": 2}, gate_config=GATE_OFF)))
    base = _pick(build_best_bets(_inputs_no_usage(gate_config=GATE_OFF)))
    shadow = off["shadow"]["games_played"]

    assert shadow["status"] == "OK" and shadow["applied"] is False
    assert shadow["would_base_p"] < shadow["base_p"] == base["base_p"]
    assert off["pillars"]["historical"]["evidence"]["games_played_source"] == "assumed_window"


def test_the_legacy_config_turns_the_gate_off():
    assert GATE in UPGRADE_B_GATES
    assert not GateConfig.legacy().on(GATE) and GateConfig().on(GATE)
    assert GateConfig.from_dict({"disabled": [GATE]}).on(GATE) is False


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
    assert shadow["applied"] is False and shadow["would_base_p"] is None
    assert _pick(build_best_bets(_inputs_no_usage(games_index={"someone else": 5})))["base_p"] == _pick(
        build_best_bets(_inputs_no_usage())
    )["base_p"]


def _without_shadow(payload):
    stripped = copy.deepcopy(payload)
    for pick in stripped["picks"]:
        pick.pop("shadow", None)
    stripped["audit"].pop("games_played_shadow", None)
    return json.dumps(stripped, sort_keys=True, default=str)


def test_with_the_gate_off_picks_are_identical_with_the_index_present_absent_or_empty():
    absent = build_best_bets(_inputs_no_usage(gate_config=GATE_OFF))
    present = build_best_bets(_inputs_no_usage(games_index={"aj brown": 1}, gate_config=GATE_OFF))
    empty = build_best_bets(_inputs_no_usage(games_index={}, gate_config=GATE_OFF))

    assert _without_shadow(present) == _without_shadow(absent)
    assert _without_shadow(empty) == _without_shadow(absent)


def test_an_empty_or_absent_index_never_changes_a_pick_even_with_the_gate_on():
    absent = build_best_bets(_inputs_no_usage())
    empty = build_best_bets(_inputs_no_usage(games_index={}))

    assert _without_shadow(empty) == _without_shadow(absent)


def test_audit_counts_statuses_and_how_many_would_move():
    payload = build_best_bets(_inputs_no_usage(games_index={"aj brown": 2}))

    audit = payload["audit"]["games_played_shadow"]
    assert audit["loaded"] is True and audit["players_indexed"] == 1
    assert audit["status_counts"] == {"APPLIED": 1}
    assert audit["moved_gt_5pts"] == 1 and audit["applied"] == 1


def test_capture_round_trips_the_index_and_older_captures_load_as_none(tmp_path):
    inputs = _inputs_no_usage(games_index={"aj brown": 2})
    loaded, _ = load_trace_inputs(save_trace_inputs(tmp_path / "a.json.gz", inputs))
    older, _ = load_trace_inputs(save_trace_inputs(tmp_path / "b.json.gz", _inputs_no_usage()))

    assert loaded.games_index == {"aj brown": 2}
    assert older.games_index is None
