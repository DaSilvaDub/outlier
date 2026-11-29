"""Capture and join of the unwired Outlier feeds for the NBA team run (shadow only).

Recorded in a separate bundle file next to each priced market; pricing, gates, sizing and the
ledger never read them. Every receipt is optional.
"""

import csv
import io
from unittest.mock import MagicMock

import pytest

from outlier_nba.outlier_feeds import (
    SHADOW_FIELDS,
    fetch_outlier_feeds,
    shadow_columns,
    shadow_csv,
)

EV = {
    "opportunities": [
        {
            "outcomeId": "o1",
            "marketType": "GAMELINE",
            "vig": 0.05,
            "deVigOdds": {"american": "+167"},
            "calculatedEV": {
                "SHIN": {"ev": 0.02, "kelly": 0.01},
                "MULTIPLICATIVE": {"ev": 0.03, "kelly": 0.02},
            },
            "devigOddsStatistics": {"books": ["PS3838"]},
        },
    ]
}
ARB = {"opportunities": [{"percent": 1.5, "bets": [{"outcomeId": "o1"}, {"outcomeId": "o9"}]}]}
INSIGHTS = {
    "insights": [
        {
            "marketOutcomeId": "o1",
            "text": "Hit 4 of 5",
            "hitRate": 0.8,
            "lastN": [True, True, True, True, False],
            "splits": [{"splitType": "HOME"}],
        },
    ]
}
LINEUPS = {
    "lineups": {
        "home": {
            "teamId": "t1",
            "alias": "BOS",
            "status": "CONFIRMED",
            "players": [{"playerId": f"p{i}"} for i in range(5)],
        },
        "away": {
            "teamId": "t2",
            "alias": "NYK",
            "status": "PROJECTED",
            "players": [{"playerId": f"q{i}"} for i in range(5)],
        },
    }
}


def _client(**overrides):
    client = MagicMock()
    client.fetch_positive_ev.return_value = EV
    client.fetch_arbitrage.return_value = ARB
    client.fetch_event_insights.return_value = INSIGHTS
    client.fetch_event_matchup.return_value = LINEUPS
    for name, value in overrides.items():
        getattr(client, name).side_effect = value
    return client


def _status(capture):
    return {r.name: r.status for r in capture.receipts}


def test_capture_indexes_each_feed_and_every_receipt_is_optional():
    capture = fetch_outlier_feeds(_client(), ["E1"])

    feeds = capture.feeds
    assert feeds["ev"]["o1"]["methods"]["SHIN"] == {"ev": 0.02, "kelly": 0.01}
    assert feeds["ev"]["o1"]["fair_american"] == "+167"
    assert feeds["arbitrage"] == {"o1": {"percent": 1.5}, "o9": {"percent": 1.5}}
    assert (
        feeds["insight"]["o1"]["hit_rate"] == 0.8 and feeds["insight"]["o1"]["split_type"] == "HOME"
    )
    assert feeds["lineups"]["E1"] == {
        "home": {"alias": "BOS", "status": "CONFIRMED", "n_players": 5},
        "away": {"alias": "NYK", "status": "PROJECTED", "n_players": 5},
    }
    assert set(_status(capture).values()) == {"OK"}
    assert capture.receipts and all(not r.required for r in capture.receipts)
    assert set(capture.raw) == {"ev", "arbitrage", "insights", "lineups"}


def test_the_league_filter_is_asked_for_nba_only():
    client = _client()

    fetch_outlier_feeds(client, ["E1"])

    assert client.fetch_positive_ev.call_args.kwargs["league"] == "NBA"
    assert client.fetch_arbitrage.call_args.kwargs["league"] == "NBA"


def test_one_failing_feed_is_isolated():
    capture = fetch_outlier_feeds(_client(fetch_arbitrage=RuntimeError("boom")), ["E1"])

    assert _status(capture)["outlier_arbitrage"] == "FAILED"
    assert capture.feeds["arbitrage"] == {}
    assert capture.feeds["ev"]["o1"]["methods"]["SHIN"]["ev"] == 0.02


def test_one_event_404_is_incomplete_and_keeps_the_other_events():
    def matchup(event_id):
        if event_id == "E2":
            raise RuntimeError("HTTP 404")
        return LINEUPS

    capture = fetch_outlier_feeds(_client(fetch_event_matchup=matchup), ["E1", "E2"])

    assert _status(capture)["outlier_lineups"] == "INCOMPLETE"
    assert set(capture.feeds["lineups"]) == {"E1"}


def test_non_dict_payloads_are_invalid_and_bare_clients_fail_soft():
    invalid = fetch_outlier_feeds(MagicMock(), ["E1"])
    assert set(_status(invalid).values()) == {"INVALID"}

    class Bare:
        pass

    bare = fetch_outlier_feeds(Bare(), ["E1"])
    assert set(_status(bare).values()) == {"FAILED"}
    assert all(not r.required for r in bare.receipts)


def test_no_events_skips_the_per_event_feeds():
    client = _client()

    capture = fetch_outlier_feeds(client, [])

    client.fetch_event_insights.assert_not_called()
    client.fetch_event_matchup.assert_not_called()
    assert _status(capture)["outlier_insights"] == "EMPTY"
    assert _status(capture)["outlier_lineups"] == "EMPTY"


ROW = {
    "event_id": "E1",
    "outcome_id": "o1",
    "market_id": "m1",
    "selection": "BOS -3.5",
    "line": "-3.5",
}


def test_shadow_columns_join_on_outcome_id_and_event_id():
    feeds = fetch_outlier_feeds(_client(), ["E1"]).feeds

    cols = shadow_columns(ROW, feeds)

    assert cols["shadow_status"] == "OK"
    assert (
        cols["ev_shin"] == 0.02 and cols["kelly_shin"] == 0.01 and cols["ev_multiplicative"] == 0.03
    )
    assert cols["fair_american"] == "+167" and cols["arb_percent"] == 1.5
    assert cols["insight_hit_rate"] == 0.8 and cols["insight_split"] == "HOME"
    assert cols["lineup_home_status"] == "CONFIRMED" and cols["lineup_away_status"] == "PROJECTED"


def test_unmatched_outcome_has_blank_feed_columns_but_keeps_lineups():
    feeds = fetch_outlier_feeds(_client(), ["E1"]).feeds

    cols = shadow_columns({**ROW, "outcome_id": "nope"}, feeds)

    assert cols["ev_shin"] == "" and cols["arb_percent"] == "" and cols["insight_hit_rate"] == ""
    assert cols["lineup_home_status"] == "CONFIRMED"


def test_missing_feeds_read_missing():
    cols = shadow_columns(ROW, None)

    assert cols["shadow_status"] == "MISSING"
    assert all(cols[f] == "" for f in SHADOW_FIELDS if f not in ROW and f != "shadow_status")


def test_shadow_csv_has_the_fixed_header_and_one_row_per_priced_row():
    feeds = fetch_outlier_feeds(_client(), ["E1"]).feeds

    rows = list(csv.DictReader(io.StringIO(shadow_csv([ROW, {**ROW, "outcome_id": "o2"}], feeds))))

    assert list(rows[0]) == list(SHADOW_FIELDS)
    assert [r["outcome_id"] for r in rows] == ["o1", "o2"]
    assert rows[0]["ev_shin"] == "0.02" and rows[1]["ev_shin"] == ""


@pytest.mark.parametrize("field", ["event_id", "outcome_id"])
def test_csv_carries_the_join_keys(field):
    assert field in SHADOW_FIELDS


def _offer(book, odds, shin_ev, max_bet):
    return {
        "outcomeId": "o1",
        "marketType": "GAMELINE",
        "vig": 0.05,
        "deVigOdds": {"american": "-158"},
        "calculatedEV": {"SHIN": {"ev": shin_ev, "kelly": shin_ev / 2}},
        "devigOddsStatistics": {"books": ["PS3838"]},
        "books": {book: {"american": odds}},
        "odds": {"american": odds, "maxBet": max_bet},
    }


def test_ev_keeps_the_best_offer_and_the_csv_names_the_book():
    client = _client()
    client.fetch_positive_ev.return_value = {
        "opportunities": [
            _offer("NOVIG", "-138", 0.0069, 58.0),
            _offer("PROPHETX", "-136", 0.0134, 200.0),
        ]
    }
    feeds = fetch_outlier_feeds(client, ["E1"]).feeds

    cols = shadow_columns(ROW, feeds)

    assert feeds["ev"]["o1"]["n_offers"] == 2
    assert cols["ev_shin"] == 0.0134
    assert (cols["ev_bet_book"], cols["ev_bet_american"], cols["ev_offers"]) == (
        "PROPHETX",
        "-136",
        2,
    )


def test_ev_best_offer_does_not_depend_on_row_order():
    rows = [_offer("NOVIG", "-138", 0.0069, 58.0), _offer("PROPHETX", "-136", 0.0134, 200.0)]
    a, b = _client(), _client()
    a.fetch_positive_ev.return_value = {"opportunities": rows}
    b.fetch_positive_ev.return_value = {"opportunities": rows[::-1]}

    assert fetch_outlier_feeds(a, []).feeds["ev"] == fetch_outlier_feeds(b, []).feeds["ev"]
