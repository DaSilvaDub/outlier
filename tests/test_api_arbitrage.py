"""Arbitrage fetcher on the shared client.

Verified live 2026-11-28 (docs/popular_ev_api_map.md section 7): the endpoint takes no params,
returns every league in one ``opportunities`` list, and ignores ``league``/``leagueId``.
"""

from outlier_scrapers.api import ARBITRAGE_PATH, OutlierApiClient

PATH = "/sportsdata/marketOpportunities/arbitrage"


def _client_recording(payload):
    calls: list[str] = []

    def fetch(path):
        calls.append(path)
        return payload

    client = OutlierApiClient(storage_state={})
    client.fetch_json = fetch  # type: ignore[assignment]
    return client, calls


def test_arbitrage_path_constant_matches_the_verified_endpoint():
    assert ARBITRAGE_PATH == PATH


def test_fetch_arbitrage_hits_the_endpoint_with_no_query_and_returns_payload_unchanged():
    payload = {"opportunities": [{"id": "x", "leagueId": "NFL"}]}
    client, calls = _client_recording(payload)

    out = client.fetch_arbitrage()

    assert calls == [PATH]
    assert out is payload


def test_fetch_arbitrage_never_puts_league_in_the_request():
    client, calls = _client_recording({"opportunities": []})

    client.fetch_arbitrage(league="NFL")

    assert calls == [PATH]


def test_fetch_arbitrage_filters_by_league_client_side_without_mutating_input():
    payload = {
        "opportunities": [
            {"id": "a", "leagueId": "NFL"},
            {"id": "b", "leagueId": "NBA"},
            {"id": "c", "leagueId": "NFL"},
        ]
    }
    client, _ = _client_recording(payload)

    out = client.fetch_arbitrage(league=" nfl ")

    assert [o["id"] for o in out["opportunities"]] == ["a", "c"]
    assert len(payload["opportunities"]) == 3


def test_fetch_arbitrage_league_filter_keeps_other_payload_keys_and_tolerates_junk_rows():
    payload = {"opportunities": ["not-a-dict", {"id": "a", "leagueId": "NFL"}], "extra": 1}
    client, _ = _client_recording(payload)

    out = client.fetch_arbitrage(league="NFL")

    assert out["extra"] == 1
    assert [o["id"] for o in out["opportunities"]] == ["a"]


def test_fetch_arbitrage_league_filter_handles_a_missing_opportunities_key():
    client, _ = _client_recording({})

    assert client.fetch_arbitrage(league="NFL") == {"opportunities": []}
