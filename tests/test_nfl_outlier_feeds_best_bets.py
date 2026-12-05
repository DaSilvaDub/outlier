"""Shadow Outlier feeds inside best bets: recorded on every pick, applied to none.

The Upgrade B live trial is pre-registered on the current scoring, so the invariant is that
a card is identical with the feeds present, absent or empty, apart from the ``shadow`` records
and their audit counts.
"""

import copy
import json

from outlier_nfl.best_bets import build_best_bets
from outlier_nfl.outlier_feeds import fetch_outlier_feeds
from outlier_nfl.trace_capture import load_trace_inputs, save_trace_inputs
from tests.test_nfl_best_bets import _inputs, _prop
from tests.test_nfl_outlier_feeds import _client


def _props():
    return [
        _prop("OVER", outcome_id="o1"),
        _prop("UNDER", odds=-110, implied=52.381, outcome_id="o2"),
    ]


def _feeds():
    return fetch_outlier_feeds(_client(), ["E1"]).feeds


def _without_shadow(payload):
    stripped = copy.deepcopy(payload)
    for pick in stripped["picks"]:
        pick.pop("shadow", None)
    stripped["audit"].pop("outlier_feeds", None)
    return json.dumps(stripped, sort_keys=True, default=str)


def test_card_is_identical_with_feeds_present_absent_or_empty():
    absent = build_best_bets(_inputs(props=_props()))
    present = build_best_bets(_inputs(props=_props(), outlier_feeds=_feeds()))
    empty = build_best_bets(_inputs(props=_props(), outlier_feeds={"version": 1}))

    assert _without_shadow(present) == _without_shadow(absent)
    assert _without_shadow(empty) == _without_shadow(absent)


def test_a_strongly_positive_feed_cannot_change_any_pick_field():
    feeds = _feeds()
    feeds["ev"]["o1"]["methods"]["SHIN"]["ev"] = 0.50
    base = build_best_bets(_inputs(props=_props()))
    shaped = build_best_bets(_inputs(props=_props(), outlier_feeds=feeds))

    for a, b in zip(base["picks"], shaped["picks"], strict=True):
        for key in ("verdict", "base_p", "final_p", "stake_fraction", "kelly_stake_fraction",
                    "pillars", "gaps", "rank"):
            assert a[key] == b[key], key


def test_every_pick_carries_a_shadow_record_that_is_never_applied():
    payload = build_best_bets(_inputs(props=_props(), outlier_feeds=_feeds()))

    for pick in payload["picks"]:
        shadow = pick["shadow"]["outlier_feeds"]
        assert shadow["status"] == "OK" and shadow["applied"] is False
    over = next(p for p in payload["picks"] if p["position"] == "OVER")
    assert over["shadow"]["outlier_feeds"]["would_delta"] == 0.01
    assert over["shadow"]["outlier_feeds"]["popular"]["unique_users"] == 50


def test_without_feeds_every_pick_reads_missing():
    payload = build_best_bets(_inputs(props=_props()))

    assert {p["shadow"]["outlier_feeds"]["status"] for p in payload["picks"]} == {"MISSING"}
    assert payload["audit"]["outlier_feeds"]["loaded"] is False


def test_audit_counts_loaded_rows_and_joined_picks_per_feed():
    payload = build_best_bets(_inputs(props=_props(), outlier_feeds=_feeds()))

    audit = payload["audit"]["outlier_feeds"]
    assert audit["loaded"] is True
    assert audit["rows"] == {"popular": 2, "ev": 2, "arbitrage": 2, "insight": 1, "matchup": 1}
    assert audit["joined_picks"] == {"popular": 2, "ev": 2, "arbitrage": 1, "insight": 1, "matchup": 2}
    assert audit["candidates"] == 2


def test_trace_capture_round_trips_the_feeds(tmp_path):
    inputs = _inputs(props=_props(), outlier_feeds=_feeds())

    path = save_trace_inputs(tmp_path / "cap.json.gz", inputs)
    loaded, _meta = load_trace_inputs(path)

    assert loaded.outlier_feeds == inputs.outlier_feeds
    assert _without_shadow(build_best_bets(loaded)) == _without_shadow(build_best_bets(inputs))


def test_an_older_capture_without_the_field_loads_as_none(tmp_path):
    path = save_trace_inputs(tmp_path / "cap.json.gz", _inputs(props=_props()))

    loaded, _meta = load_trace_inputs(path)

    assert loaded.outlier_feeds is None
