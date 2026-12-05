"""Popular (popularBets) and EV+ (positiveEV) fetchers on the NFL client.

The NFL client is intentionally decoupled from ``outlier_scrapers``, so it carries its own
copy of the positiveEV param rules (verified live 2026-11-28, docs/popular_ev_api_map.md).
"""

from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest

from outlier_nfl.api import OutlierNflApiClient
from outlier_nfl.constants import DEVIG_METHODS, POSITIVE_EV_ENDPOINT

EV_PATH = "/sportsdata/marketOpportunities/positiveEV"


def _client(payload):
    client = OutlierNflApiClient(bearer_token="test_token")
    client.fetch_json = MagicMock(return_value=payload)  # type: ignore[method-assign]
    return client


def _called_path(client) -> str:
    return client.fetch_json.call_args.args[0]


def _qs(path: str) -> dict[str, list[str]]:
    return parse_qs(urlparse("http://x" + path).query)


def test_constants_match_verified_endpoints():
    assert POSITIVE_EV_ENDPOINT == EV_PATH
    assert DEVIG_METHODS == frozenset(
        {"MULTIPLICATIVE", "ADDITIVE", "POWER", "SHIN", "PROBIT", "WORSTCASE", "AVERAGE"}
    )


def test_fetch_popular_bets_defaults_to_nfl_and_returns_payload_unchanged():
    payload = {"etag": "e", "content": {"leagueId": "NFL", "bets": []}}
    client = _client(payload)

    out = client.fetch_popular_bets()

    assert _called_path(client) == "/sportsdata/leagues/NFL/popularBets"
    assert out is payload


def test_fetch_popular_bets_accepts_another_league():
    client = _client({"content": {"bets": []}})

    client.fetch_popular_bets(league=" ncaafb ")

    assert _called_path(client) == "/sportsdata/leagues/NCAAFB/popularBets"


def test_fetch_positive_ev_filters_to_nfl_by_default_and_sends_no_league_param():
    payload = {
        "opportunities": [
            {"outcomeId": "a", "leagueId": "NFL"},
            {"outcomeId": "b", "leagueId": "SOCCER"},
        ]
    }
    client = _client(payload)

    out = client.fetch_positive_ev()

    assert _called_path(client) == EV_PATH
    assert [o["outcomeId"] for o in out["opportunities"]] == ["a"]
    assert len(payload["opportunities"]) == 2


def test_fetch_positive_ev_league_none_returns_every_league():
    payload = {"opportunities": [{"leagueId": "NFL"}, {"leagueId": "NBA"}]}
    client = _client(payload)

    out = client.fetch_positive_ev(league=None)

    assert out["opportunities"] == payload["opportunities"]


def test_fetch_positive_ev_encodes_query_with_literal_commas():
    client = _client({"opportunities": []})

    client.fetch_positive_ev(
        req_books=["ps3838", "NOVIG"], weights=[50, 50], min_books=2, devig_method="shin"
    )

    path = _called_path(client)
    assert "reqBooks=PS3838,NOVIG" in path
    assert _qs(path) == {
        "reqBooks": ["PS3838,NOVIG"],
        "weights": ["50,50"],
        "minBooks": ["2"],
        "devigMethod": ["SHIN"],
    }


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"devig_method": "WORST_CASE"}, "devig_method"),
        ({"weights": [50]}, "weights"),
        ({"req_books": ["PS3838", "NOVIG"], "weights": [50]}, "weights"),
        ({"req_books": ["PS3838"], "weights": [0]}, "weights"),
        ({"min_books": 0}, "min_books"),
        ({"req_books": ["PS3838", " "]}, "req_books"),
    ],
)
def test_invalid_positive_ev_params_raise_before_any_request(kwargs, match):
    client = _client({"opportunities": []})

    with pytest.raises(ValueError, match=match):
        client.fetch_positive_ev(**kwargs)

    client.fetch_json.assert_not_called()
