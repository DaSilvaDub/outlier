"""Arbitrage fetcher on the NFL client (decoupled from ``outlier_scrapers``)."""

from unittest.mock import MagicMock

from outlier_nfl.api import OutlierNflApiClient
from outlier_nfl.constants import ARBITRAGE_ENDPOINT

PATH = "/sportsdata/marketOpportunities/arbitrage"


def _client(payload):
    client = OutlierNflApiClient(bearer_token="test_token")
    client.fetch_json = MagicMock(return_value=payload)  # type: ignore[method-assign]
    return client


def test_constant_matches_the_verified_endpoint():
    assert ARBITRAGE_ENDPOINT == PATH


def test_fetch_arbitrage_filters_to_nfl_by_default_and_sends_no_league_param():
    payload = {
        "opportunities": [
            {"id": "a", "leagueId": "NFL"},
            {"id": "b", "leagueId": "NBA"},
        ]
    }
    client = _client(payload)

    out = client.fetch_arbitrage()

    client.fetch_json.assert_called_once_with(PATH)
    assert [o["id"] for o in out["opportunities"]] == ["a"]
    assert len(payload["opportunities"]) == 2


def test_fetch_arbitrage_league_none_returns_the_payload_unchanged():
    payload = {"opportunities": [{"leagueId": "NFL"}, {"leagueId": "NBA"}]}
    client = _client(payload)

    out = client.fetch_arbitrage(league=None)

    assert out is payload


def test_fetch_arbitrage_accepts_another_league_case_insensitively():
    client = _client({"opportunities": [{"id": "a", "leagueId": "NBA"}, {"leagueId": "NFL"}]})

    out = client.fetch_arbitrage(league=" nba ")

    assert [o["id"] for o in out["opportunities"]] == ["a"]
