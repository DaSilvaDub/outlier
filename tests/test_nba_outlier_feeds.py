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


def _league_event_status(capture):
    """Statuses of the feeds that need no team ids (injuries is EMPTY without them)."""
    return {s for n, s in _status(capture).items() if n != "outlier_injuries"}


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
    assert _league_event_status(capture) == {"OK"}
    assert capture.receipts and all(not r.required for r in capture.receipts)
    assert set(capture.raw) == {"ev", "arbitrage", "insights", "lineups", "injuries"}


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
    assert _league_event_status(invalid) == {"INVALID"}

    class Bare:
        pass

    bare = fetch_outlier_feeds(Bare(), ["E1"])
    assert _league_event_status(bare) == {"FAILED"}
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


def _injuries(*players):
    return {
        "leagueId": "NBA",
        "teamId": "t",
        "players": [
            {
                "playerId": f"p{i}",
                "position": "G",
                "injury": {"status": status, "lastUpdated": updated},
            }
            for i, (status, updated) in enumerate(players)
        ],
    }


TEAMS = {"E1": ("t_home", "t_away")}


def _injury_client(by_team):
    client = _client()
    client.fetch_team_injuries.side_effect = lambda league, team_id: by_team[team_id]
    return client


def test_injuries_are_fetched_once_per_team_and_summarised_per_event_side():
    by_team = {
        "t_home": _injuries(
            ("Out", "2026-11-29T10:00:00Z"),
            ("Out for Season", "2026-11-28T09:00:00Z"),
            ("Questionable", "2026-11-29T12:30:00Z"),
        ),
        "t_away": _injuries(
            ("Probable", "2026-11-29T08:00:00Z"), ("Doubtful", "2026-11-29T11:00:00Z")
        ),
    }
    client = _injury_client(by_team)

    capture = fetch_outlier_feeds(
        client, ["E1", "E2"], team_ids={**TEAMS, "E2": ("t_home", "t_away")}
    )

    assert client.fetch_team_injuries.call_count == 2  # shared teams are not refetched
    assert client.fetch_team_injuries.call_args_list[0].args[0] == "NBA"
    inj = capture.feeds["injuries"]["E1"]
    assert inj["home"] == {"out": 2, "uncertain": 1, "latest_update": "2026-11-29T12:30:00Z"}
    assert inj["away"] == {"out": 0, "uncertain": 1, "latest_update": "2026-11-29T11:00:00Z"}
    assert capture.feeds["injuries"]["E2"] == inj
    assert _status(capture)["outlier_injuries"] == "OK"
    assert all(not r.required for r in capture.receipts)
    assert set(capture.raw["injuries"]) == {"t_home", "t_away"}


def test_one_failing_team_is_incomplete_and_keeps_the_rest():
    def injuries(league, team_id):
        if team_id == "t_away":
            raise RuntimeError("HTTP 404")
        return _injuries(("Out", "2026-11-29T10:00:00Z"))

    client = _client()
    client.fetch_team_injuries.side_effect = injuries

    capture = fetch_outlier_feeds(client, ["E1"], team_ids=TEAMS)

    assert _status(capture)["outlier_injuries"] == "INCOMPLETE"
    assert capture.feeds["injuries"]["E1"]["home"]["out"] == 1
    assert capture.feeds["injuries"]["E1"]["away"] is None


def test_without_team_ids_injuries_are_skipped_not_failed():
    client = _client()

    capture = fetch_outlier_feeds(client, ["E1"])

    client.fetch_team_injuries.assert_not_called()
    assert _status(capture)["outlier_injuries"] == "EMPTY"
    assert capture.feeds["injuries"] == {}


def test_injury_columns_join_on_event_id_and_stay_blank_without_data():
    feeds = fetch_outlier_feeds(
        _injury_client(
            {
                "t_home": _injuries(("Out", "2026-11-29T10:00:00Z")),
                "t_away": _injuries(("Questionable", "2026-11-29T11:00:00Z")),
            }
        ),
        ["E1"],
        team_ids=TEAMS,
    ).feeds

    cols = shadow_columns(ROW, feeds)
    blank = shadow_columns({**ROW, "event_id": "E9"}, feeds)

    assert (cols["inj_home_out"], cols["inj_home_uncertain"]) == (1, 0)
    assert (cols["inj_away_out"], cols["inj_away_uncertain"]) == (0, 1)
    assert cols["inj_latest_update"] == "2026-11-29T11:00:00Z"
    assert blank["inj_home_out"] == "" and blank["inj_latest_update"] == ""


def test_a_client_without_the_injury_method_fails_soft():
    class Bare:
        pass

    capture = fetch_outlier_feeds(Bare(), ["E1"], team_ids=TEAMS)

    assert _status(capture)["outlier_injuries"] == "FAILED"


def test_latest_update_compares_instants_not_strings_across_utc_offsets():
    # 09:00-0800 is 17:00Z, later than 10:00Z even though it sorts earlier as text.
    by_team = {
        "t_home": _injuries(("Out", "2026-11-29T09:00:00-0800")),
        "t_away": _injuries(("Out", "2026-11-29T10:00:00Z")),
    }

    feeds = fetch_outlier_feeds(_injury_client(by_team), ["E1"], team_ids=TEAMS).feeds

    assert feeds["injuries"]["E1"]["home"]["latest_update"] == "2026-11-29T09:00:00-0800"
    cols = shadow_columns(ROW, feeds)
    assert cols["inj_latest_update"] == "2026-11-29T09:00:00-0800"


def test_an_unparseable_update_time_is_ignored_not_fatal():
    feeds = fetch_outlier_feeds(
        _injury_client(
            {
                "t_home": _injuries(("Out", "not a time"), ("Out", "2026-11-29T10:00:00Z")),
                "t_away": _injuries(),
            }
        ),
        ["E1"],
        team_ids=TEAMS,
    ).feeds

    assert feeds["injuries"]["E1"]["home"] == {
        "out": 2,
        "uncertain": 0,
        "latest_update": "2026-11-29T10:00:00Z",
    }
    assert feeds["injuries"]["E1"]["away"]["latest_update"] is None
