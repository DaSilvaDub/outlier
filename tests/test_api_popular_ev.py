"""Popular (popularBets) and EV+ (positiveEV) fetchers on the shared client.

Behavior pinned here was verified live on 2026-11-28 (docs/popular_ev_api_map.md):
positiveEV has no server-side league filter; an unknown devigMethod returns HTTP 502
(which the client would retry); ``weights`` without ``reqBooks`` returns HTTP 400; and
list params are comma-separated with one weight per book.
"""

from urllib.parse import parse_qs, urlparse

import pytest

from outlier_scrapers.api import DEVIG_METHODS, OutlierApiClient

EV_PATH = "/sportsdata/marketOpportunities/positiveEV"


def _client_recording(payload):
    calls: list[str] = []

    def fetch(path):
        calls.append(path)
        return payload

    client = OutlierApiClient(storage_state={})
    client.fetch_json = fetch  # type: ignore[assignment]
    return client, calls


def _qs(path: str) -> dict[str, list[str]]:
    return parse_qs(urlparse("http://x" + path).query)


def test_fetch_popular_bets_hits_league_endpoint_and_returns_payload_unchanged():
    payload = {"etag": "e", "content": {"leagueId": "NFL", "bets": [{"outcomeId": "o1"}]}}
    client, calls = _client_recording(payload)

    out = client.fetch_popular_bets(" nfl ")

    assert calls == ["/sportsdata/leagues/NFL/popularBets"]
    assert out is payload


def test_fetch_positive_ev_without_args_sends_no_query_string():
    client, calls = _client_recording({"opportunities": []})

    client.fetch_positive_ev()

    assert calls == [EV_PATH]


def test_fetch_positive_ev_encodes_books_weights_min_books_and_method():
    client, calls = _client_recording({"opportunities": []})

    client.fetch_positive_ev(
        req_books=["PS3838", "NOVIG"], weights=[50, 50], min_books=2, devig_method="shin"
    )

    path = calls[0]
    assert path.startswith(EV_PATH + "?")
    params = _qs(path)
    assert params == {
        "reqBooks": ["PS3838,NOVIG"],
        "weights": ["50,50"],
        "minBooks": ["2"],
        "devigMethod": ["SHIN"],
    }


def test_fetch_positive_ev_never_puts_league_in_the_request():
    client, calls = _client_recording({"opportunities": []})

    client.fetch_positive_ev(league="NFL")

    assert calls == [EV_PATH]


def test_fetch_positive_ev_filters_by_league_client_side_without_mutating_input():
    payload = {
        "opportunities": [
            {"outcomeId": "a", "leagueId": "NFL"},
            {"outcomeId": "b", "leagueId": "SOCCER"},
            {"outcomeId": "c", "leagueId": "NFL"},
        ]
    }
    client, _ = _client_recording(payload)

    out = client.fetch_positive_ev(league=" nfl ")

    assert [o["outcomeId"] for o in out["opportunities"]] == ["a", "c"]
    assert len(payload["opportunities"]) == 3


@pytest.mark.parametrize("method", sorted(DEVIG_METHODS))
def test_every_verified_devig_method_is_accepted(method):
    client, calls = _client_recording({"opportunities": []})

    client.fetch_positive_ev(devig_method=method.lower())

    assert _qs(calls[0]) == {"devigMethod": [method]}


def test_devig_methods_match_the_set_seen_in_live_calculated_ev():
    assert DEVIG_METHODS == frozenset(
        {"MULTIPLICATIVE", "ADDITIVE", "POWER", "SHIN", "PROBIT", "WORSTCASE", "AVERAGE"}
    )


@pytest.mark.parametrize("bad", ["WORST_CASE", "LOGARITHMIC", "bogus", ""])
def test_unknown_devig_method_raises_before_any_request(bad):
    client, calls = _client_recording({"opportunities": []})

    with pytest.raises(ValueError, match="devig_method"):
        client.fetch_positive_ev(devig_method=bad)

    assert calls == []


def test_weights_without_req_books_raises_before_any_request():
    client, calls = _client_recording({"opportunities": []})

    with pytest.raises(ValueError, match="weights"):
        client.fetch_positive_ev(weights=[50])

    assert calls == []


def test_weights_count_must_match_book_count():
    client, calls = _client_recording({"opportunities": []})

    with pytest.raises(ValueError, match="weights"):
        client.fetch_positive_ev(req_books=["PS3838", "NOVIG"], weights=[50])

    assert calls == []


@pytest.mark.parametrize("bad_weight", [0, -5])
def test_non_positive_weight_raises(bad_weight):
    client, calls = _client_recording({"opportunities": []})

    with pytest.raises(ValueError, match="weights"):
        client.fetch_positive_ev(req_books=["PS3838"], weights=[bad_weight])

    assert calls == []


@pytest.mark.parametrize("bad", [0, -1])
def test_min_books_must_be_positive(bad):
    client, calls = _client_recording({"opportunities": []})

    with pytest.raises(ValueError, match="min_books"):
        client.fetch_positive_ev(min_books=bad)

    assert calls == []


def test_req_books_is_uppercased_and_blank_entries_rejected():
    client, calls = _client_recording({"opportunities": []})

    client.fetch_positive_ev(req_books=["ps3838"])
    assert _qs(calls[0]) == {"reqBooks": ["PS3838"]}

    with pytest.raises(ValueError, match="req_books"):
        client.fetch_positive_ev(req_books=["PS3838", " "])
