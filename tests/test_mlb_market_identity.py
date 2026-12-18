"""MLB market identity must round-trip, and the candidate gate must fail closed.

Pitcher strikeouts and team runs are the only MLB prop families that may
survive. A raw home-run or batting-walks label, and a team hits/walks/strikeout
prop, must not become a candidate just because the code failed to resolve.
"""

from outlier_scrapers.normalizer import normalize_games, normalize_player_props
from outlier_scrapers.pack_selection import _resolve_candidate_identity
from outlier_scrapers.registry import get_sport_config, normalize_market


def _schedule():
    return {
        "events": [
            {
                "eventId": "e1",
                "id": "e1",
                "status": "scheduled",
                "away": {"alias": "NYY", "teamId": "10", "id": "a1", "name": "Yankees"},
                "home": {"alias": "BOS", "teamId": "20", "id": "h1", "name": "Red Sox"},
            }
        ]
    }


def _player_prop(market_id, proposition, label):
    return {
        "outcome": {
            "eventId": "e1",
            "outcomeId": f"{market_id}-over",
            "teamId": "10",
            "oppTeamId": "20",
            "position": "OVER",
            "line": 5.5,
            "marketLabel": label,
            "proposition": proposition,
            "marketId": market_id,
            "bestOdds": -110,
            "books": [],
            "bookOdds": {},
        },
        "stats": {},
    }


def _card(**extra):
    side = extra.pop("side", "OVER")
    card = {
        "headline_side": side,
        "card_id": extra.get("market_id", "m1"),
        "scope": "full_game",
        "team": "NYY",
        "matchup": "NYY @ BOS",
        "sides": {side: {"outcome_id": "o1", "line": 5.5, "best_odds": -110}},
    }
    card.update(extra)
    return card


def _identity(**extra):
    return _resolve_candidate_identity(_card(**extra), [], {}, "MLB")


def test_compact_identity_keys_round_trip_so_r_home_run_and_batting_walks():
    mlb = get_sport_config("MLB")
    assert normalize_market(mlb, "SO") == "SO"
    assert normalize_market(mlb, "R") == "R"
    assert normalize_market(mlb, "Home Run") == "HR"
    assert normalize_market(mlb, "Batting Walks") == "BB"
    # Existing strikeout token. Fail-closed must still admit it as SO.
    assert normalize_market(mlb, "K") == "SO"


def test_canonical_so_player_prop_survives_generation():
    rows = normalize_player_props(
        {"props": [_player_prop("m-so", "SO", "Gerrit Cole - SO")]},
        _schedule(),
        get_sport_config("MLB"),
    )
    assert [row["market"] for row in rows] == ["SO"]


def test_canonical_r_team_prop_survives_generation_and_other_team_props_do_not():
    res = normalize_games(
        config=get_sport_config("MLB"),
        schedule_payload=_schedule(),
        events_payloads=[
            {
                "eventId": "e1",
                "markets": [
                    {
                        "marketId": "m-runs",
                        "marketType": "TEAM_PROP",
                        "proposition": "R",
                        "label": "R",
                        "teamId": "h1",
                        "outcomes": [{"id": "o-r", "position": "OVER", "line": 4.5}],
                    },
                    {
                        "marketId": "m-hits",
                        "marketType": "TEAM_PROP",
                        "proposition": "HITS",
                        "label": "Hits",
                        "teamId": "h1",
                        "outcomes": [{"id": "o-h", "position": "OVER", "line": 8.5}],
                    },
                    {
                        "marketId": "m-walks",
                        "marketType": "TEAM_PROP",
                        "proposition": "WALKS",
                        "label": "Walks",
                        "teamId": "h1",
                        "outcomes": [{"id": "o-bb", "position": "OVER", "line": 3.5}],
                    },
                    {
                        "marketId": "m-team-so",
                        "marketType": "TEAM_PROP",
                        "proposition": "SO",
                        "label": "SO",
                        "teamId": "h1",
                        "outcomes": [{"id": "o-so", "position": "OVER", "line": 7.5}],
                    },
                ],
            }
        ],
        source_url="fixture://mlb-identity",
    )
    kept = {row["market_id"] for row in res["records"]}
    assert "m-runs" in kept
    assert kept.isdisjoint({"m-hits", "m-walks", "m-team-so"})


def test_candidate_gate_drops_home_run_batting_walks_and_unresolved_player_props():
    home_run = _identity(
        player="Aaron Judge",
        player_id="aaron-judge",
        market="Home Run",
        market_type="PLAYER_PROP",
        proposition="Home Run",
    )
    walks = _identity(
        player="Aaron Judge",
        player_id="aaron-judge",
        market="Batting Walks",
        market_type="PLAYER_PROP",
        proposition="Batting Walks",
    )
    unresolved = _identity(
        player="Aaron Judge",
        player_id="aaron-judge",
        market="Mystery Barrel Prop",
        market_type="PLAYER_PROP",
        proposition="Mystery Barrel Prop",
    )
    assert home_run is None
    assert walks is None
    assert unresolved is None


def test_candidate_gate_drops_team_hits_walks_and_does_not_rewrite_team_so():
    hits = _identity(market="HITS", market_type="TEAM_PROP", proposition="HITS")
    walks = _identity(market="WALKS", market_type="TEAM_PROP", proposition="WALKS")
    team_so = _identity(market="SO", market_type="TEAM_PROP", proposition="STRIKEOUTS")
    assert hits is None
    assert walks is None
    assert team_so is None, (team_so or {}).get("market_type")


def test_candidate_gate_keeps_pitcher_so_team_runs_and_gamelines():
    pitcher_so = _identity(
        player="Gerrit Cole",
        player_id="gerrit-cole",
        market="SO",
        market_type="PLAYER_PROP",
        proposition="SO",
    )
    strikeout_k = _identity(
        player="Gerrit Cole",
        player_id="gerrit-cole",
        market="K",
        market_type="PLAYER_PROP",
        proposition="K",
    )
    team_runs = _identity(market="R", market_type="TEAM_PROP", proposition="R")
    team_total = _identity(market="TOTAL", market_type="TEAM_PROP", proposition="TOTAL")
    moneyline = _identity(
        side="HOME",
        market="MONEYLINE",
        market_type="GAMELINE",
        proposition="MONEYLINE",
    )
    assert pitcher_so is not None and pitcher_so["market_type"] == "SO"
    assert strikeout_k is not None
    assert team_runs is not None and team_runs["market_type"] == "TEAM_PROP"
    assert team_total is not None and team_total["market_type"] == "TEAM_PROP"
    assert moneyline is not None
