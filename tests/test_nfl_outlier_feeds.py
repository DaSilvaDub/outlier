"""Capture and join of the unwired Outlier feeds for NFL best bets (shadow only).

Design: docs/plans/2026-11-29-nfl-outlier-feeds-shadow-design.md. These feeds are recorded on
each candidate and never applied; every receipt they emit is optional.
"""

from unittest.mock import MagicMock

import pytest

from outlier_nfl.outlier_feeds import SHADOW_VERSION, fetch_outlier_feeds, shadow_for

POPULAR = {
    "etag": "e",
    "content": {
        "bets": [
            {"outcomeId": "o1", "uniqueUsers": 50,
             "activityCounts": {"PICK_ADDED": 30, "PICK_VIEWED": 20}},
            {"outcomeId": "o2", "uniqueUsers": 40, "activityCounts": {"PICK_ADDED": 10}},
        ]
    },
}
EV = {
    "opportunities": [
        {"outcomeId": "o1", "marketType": "PLAYER_PROP", "vig": 0.05,
         "deVigOdds": {"american": "+167"},
         "calculatedEV": {"SHIN": {"ev": 0.02, "kelly": 0.01},
                          "MULTIPLICATIVE": {"ev": 0.03, "kelly": 0.02}},
         "devigOddsStatistics": {"books": ["PS3838"]}},
        {"outcomeId": "o2", "marketType": "PLAYER_PROP", "vig": 0.04,
         "deVigOdds": {"american": "-110"},
         "calculatedEV": {"SHIN": {"ev": 0.004, "kelly": 0.001}},
         "devigOddsStatistics": {"books": ["PS3838"]}},
    ]
}
ARB = {"opportunities": [{"percent": 1.5, "bets": [{"outcomeId": "o1"}, {"outcomeId": "o9"}]}]}
INSIGHTS = {
    "insights": [
        {"marketOutcomeId": "o1", "text": "Hit 4 of 5", "hitRate": 0.8,
         "lastN": [True, True, True, True, False], "splits": [{"splitType": "HOME"}]},
    ]
}
MATCHUP = {
    "home": {"teamId": "t1", "alias": "PHI"},
    "away": {"teamId": "t2", "alias": "DAL"},
    "teamComparison": {"overall": {
        "home": [{"id": "points", "num": 259.0, "compRangeMin": 100.0,
                  "compRangeMax": 400.0, "compRangeAvg": 250.0}],
        "away": [{"id": "points", "num": 242.0, "compRangeMin": 100.0,
                  "compRangeMax": 400.0, "compRangeAvg": 250.0}],
    }},
}


def _client(**overrides):
    client = MagicMock()
    client.fetch_popular_bets.return_value = POPULAR
    client.fetch_positive_ev.return_value = EV
    client.fetch_arbitrage.return_value = ARB
    client.fetch_event_insights.return_value = INSIGHTS
    client.fetch_event_matchup.return_value = MATCHUP
    for name, value in overrides.items():
        getattr(client, name).side_effect = value
    return client


def _status(capture):
    return {r.name: r.status for r in capture.receipts}


def test_capture_builds_a_compact_index_for_every_feed_with_ok_receipts():
    capture = fetch_outlier_feeds(_client(), ["E1"])

    feeds = capture.feeds
    assert feeds["version"] == SHADOW_VERSION
    assert feeds["popular"]["o1"] == {"unique_users": 50, "pick_added": 30, "pick_viewed": 20, "rank": 1}
    assert feeds["popular"]["o2"]["rank"] == 2
    assert feeds["ev"]["o1"]["methods"]["SHIN"] == {"ev": 0.02, "kelly": 0.01}
    assert feeds["ev"]["o1"]["fair_american"] == "+167"
    assert feeds["arbitrage"] == {"o1": {"percent": 1.5}, "o9": {"percent": 1.5}}
    assert feeds["insight"]["o1"] == {"text": "Hit 4 of 5", "hit_rate": 0.8,
                                      "last_n": [True, True, True, True, False],
                                      "split_type": "HOME"}
    assert feeds["matchup"]["E1"]["home"]["alias"] == "PHI"
    assert feeds["matchup"]["E1"]["home"]["stats"]["points"]["num"] == 259.0
    assert set(_status(capture).values()) == {"OK"}
    assert set(capture.raw) == {"popular", "ev", "arbitrage", "insights", "matchup"}


def test_every_receipt_is_optional():
    capture = fetch_outlier_feeds(_client(), ["E1"])

    assert capture.receipts and all(not r.required for r in capture.receipts)


def test_one_failing_feed_is_isolated_and_leaves_the_others():
    capture = fetch_outlier_feeds(_client(fetch_popular_bets=RuntimeError("boom")), ["E1"])

    assert _status(capture)["outlier_popular"] == "FAILED"
    assert capture.feeds["popular"] == {}
    assert capture.feeds["ev"]["o1"]["methods"]["SHIN"]["ev"] == 0.02
    assert all(not r.required for r in capture.receipts)


def test_non_dict_payload_is_invalid_not_a_crash():
    client = MagicMock()  # every fetch_* returns a MagicMock, as in tests/test_nfl_pipeline.py

    capture = fetch_outlier_feeds(client, ["E1"])

    assert set(_status(capture).values()) == {"INVALID"}
    assert capture.feeds["popular"] == {} and capture.feeds["ev"] == {}


@pytest.mark.parametrize(
    "payload",
    [
        {"teamComparison": "n/a", "home": {}, "away": {}},
        {"teamComparison": [{"overall": {}}], "home": {}, "away": {}},
        {"teamComparison": {"overall": [{"home": []}]}, "home": {}, "away": {}},
    ],
)
def test_a_non_dict_team_comparison_degrades_to_empty_stats(payload):
    """A wrong nested type reads as absent, so the event still indexes."""
    client = _client()
    client.fetch_event_matchup.return_value = payload

    capture = fetch_outlier_feeds(client, ["E1"])

    assert _status(capture)["outlier_matchup"] == "OK"
    assert capture.feeds["matchup"]["E1"]["home"]["stats"] == {}
    assert capture.feeds["matchup"]["E1"]["away"]["stats"] == {}


@pytest.mark.parametrize(
    "feed,receipt_name,payload",
    [
        ("fetch_popular_bets", "outlier_popular", {"content": {"bets": 1}}),
        ("fetch_positive_ev", "outlier_ev", {"opportunities": 1}),
        ("fetch_arbitrage", "outlier_arbitrage", {"opportunities": [{"bets": 1}]}),
        ("fetch_event_insights", "outlier_insights", {"insights": 1}),
        ("fetch_event_matchup", "outlier_matchup",
         {"teamComparison": {"overall": {"home": 1, "away": 1}}}),
    ],
)
def test_an_unindexable_payload_is_invalid_not_a_crash(feed, receipt_name, payload):
    """A dict payload whose nested shape cannot be read must not abort a live run."""
    client = _client()
    getattr(client, feed).return_value = payload

    capture = fetch_outlier_feeds(client, ["E1"])

    statuses = _status(capture)
    assert statuses[receipt_name] == "INVALID"
    # Every other feed is untouched by the one failure.
    assert [name for name, status in statuses.items() if status == "INVALID"] == [receipt_name]
    assert all(not r.required for r in capture.receipts)


def test_one_unindexable_event_keeps_the_other_events():
    client = _client()
    unindexable = {"teamComparison": {"overall": {"home": 1, "away": 1}}}
    client.fetch_event_matchup.side_effect = (
        lambda e: unindexable if e == "E1" else MATCHUP
    )

    capture = fetch_outlier_feeds(client, ["E1", "E2"])

    assert _status(capture)["outlier_matchup"] == "INCOMPLETE"
    assert set(capture.feeds["matchup"]) == {"E2"}


def test_no_slate_events_skips_per_event_feeds_without_failing():
    client = _client()

    capture = fetch_outlier_feeds(client, [])

    client.fetch_event_insights.assert_not_called()
    client.fetch_event_matchup.assert_not_called()
    assert _status(capture)["outlier_insights"] == "EMPTY"
    assert _status(capture)["outlier_matchup"] == "EMPTY"


def test_shadow_joins_on_outcome_id_and_records_the_features():
    feeds = fetch_outlier_feeds(_client(), ["E1"]).feeds
    prop = {"outcome_id": "o1", "event_id": "E1", "team": "PHI", "opponent": "DAL"}

    shadow = shadow_for(prop, feeds)

    assert shadow["status"] == "OK" and shadow["applied"] is False
    assert shadow["version"] == SHADOW_VERSION
    assert shadow["popular"]["unique_users"] == 50
    assert shadow["ev"]["methods"]["SHIN"]["ev"] == 0.02
    assert shadow["arbitrage"] == {"percent": 1.5}
    assert shadow["insight"]["hit_rate"] == 0.8
    assert shadow["matchup"]["team"]["points"]["num"] == 259.0
    assert shadow["matchup"]["opponent"]["points"]["num"] == 242.0


@pytest.mark.parametrize(
    ("outcome_id", "expected"),
    [("o1", 0.01), ("o2", 0.0), ("nope", 0.0)],
)
def test_would_delta_is_move_delta_only_when_shin_ev_is_at_least_one_percent(outcome_id, expected):
    feeds = fetch_outlier_feeds(_client(), ["E1"]).feeds

    shadow = shadow_for({"outcome_id": outcome_id, "event_id": "E1"}, feeds)

    assert shadow["would_delta"] == expected


def test_missing_feeds_read_missing_with_no_delta():
    shadow = shadow_for({"outcome_id": "o1", "event_id": "E1"}, None)

    assert shadow["status"] == "MISSING"
    assert shadow["would_delta"] == 0.0 and shadow["applied"] is False
    assert shadow["popular"] is None and shadow["ev"] is None


def test_matchup_is_none_when_the_team_alias_matches_neither_side():
    feeds = fetch_outlier_feeds(_client(), ["E1"]).feeds

    shadow = shadow_for({"outcome_id": "o1", "event_id": "E1", "team": "KC", "opponent": "LV"}, feeds)

    assert shadow["matchup"] is None


def test_a_client_without_the_feed_methods_fails_soft():
    class Bare:  # like the frozen test client and rebuild's archived client
        pass

    capture = fetch_outlier_feeds(Bare(), ["E1"])

    assert set(_status(capture).values()) == {"FAILED"}
    assert all(not r.required for r in capture.receipts)
    assert capture.feeds["popular"] == {} and capture.feeds["insight"] == {}


def _offer(book, odds, shin_ev, max_bet):
    return {
        "outcomeId": "o1", "marketType": "PLAYER_PROP", "vig": 0.05,
        "deVigOdds": {"american": "-158"},
        "calculatedEV": {"SHIN": {"ev": shin_ev, "kelly": shin_ev / 2}},
        "devigOddsStatistics": {"books": ["PS3838"]},
        "books": {book: {"american": odds}},
        "odds": {"american": odds, "maxBet": max_bet},
    }


def test_ev_keeps_the_best_offer_when_several_books_quote_the_same_outcome():
    ev = {"opportunities": [
        _offer("NOVIG", "-138", 0.0069, 58.0),
        _offer("PROPHETX", "-136", 0.0134, 200.0),
        _offer("BETRIVERS", "-140", 0.0020, 100.0),
    ]}
    client = _client()
    client.fetch_positive_ev.return_value = ev

    row = fetch_outlier_feeds(client, ["E1"]).feeds["ev"]["o1"]

    assert row["methods"]["SHIN"]["ev"] == 0.0134
    assert (row["bet_book"], row["bet_american"], row["max_bet"]) == ("PROPHETX", "-136", 200.0)
    assert row["n_offers"] == 3


def test_ev_best_offer_does_not_depend_on_row_order():
    rows = [_offer("NOVIG", "-138", 0.0069, 58.0), _offer("PROPHETX", "-136", 0.0134, 200.0)]
    forward, backward = _client(), _client()
    forward.fetch_positive_ev.return_value = {"opportunities": rows}
    backward.fetch_positive_ev.return_value = {"opportunities": rows[::-1]}

    assert (fetch_outlier_feeds(forward, []).feeds["ev"]["o1"]
            == fetch_outlier_feeds(backward, []).feeds["ev"]["o1"])


def test_ev_rows_without_book_or_price_fields_still_index():
    row = fetch_outlier_feeds(_client(), ["E1"]).feeds["ev"]["o1"]

    assert row["bet_book"] is None and row["bet_american"] is None and row["n_offers"] == 1
