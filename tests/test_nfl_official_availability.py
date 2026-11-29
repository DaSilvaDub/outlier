import json
from datetime import datetime, timezone

from outlier_nfl.official_availability import (
    CLUB_NEWS, LEAGUE_NEWS, collect_official_availability, parse_game_day_article,
)

EVENT = {"eventId": "den-pit", "scheduledTime": "2026-11-27T20:00:00Z",
         "away": {"alias": "DEN"}, "home": {"alias": "PIT"}}
CAPTURED = datetime(2026, 11, 27, 19, tzinfo=timezone.utc)


def article(headline, body, modified="2026-11-27T18:45:00Z"):
    return '<script type="application/ld+json">' + json.dumps({
        "headline": headline, "articleBody": body,
        "datePublished": "2026-11-27T18:30:00Z", "dateModified": modified,
    }) + "</script>"


def test_collects_league_inactives_and_explicit_club_statuses():
    slug = "week-12-inactives"
    pages = {
        base: f'<a href="/news/{slug}">Inactives</a>'
        for base in (LEAGUE_NEWS, *CLUB_NEWS.values())
    }
    pages[LEAGUE_NEWS + slug] = article("Week 12 inactives", (
        "BRONCOS\nQB Sam Ehlinger (emergency third QB)\n\nSTEELERS\nLB Cole Holcomb"
    ))
    pages[CLUB_NEWS["DEN"] + slug] = article(
        "Broncos inactives vs. Steelers",
        "Running back Tyler Badie is officially poised to make his return to game action.",
    )
    pages[CLUB_NEWS["PIT"] + slug] = article(
        "Steelers inactives vs. Broncos",
        "The Steelers head into today's game with Mason Rudolph starting at quarterback.",
    )
    props = [
        {"event_id": "den-pit", "team": team, "player_name": name, "player_id": pid}
        for team, name, pid in (
            ("DEN", "Sam Ehlinger", "sam"), ("DEN", "Tyler Badie", "tyler"),
            ("DEN", "Bo Nix", "bo"), ("PIT", "Mason Rudolph", "mason"),
        )
    ]
    result = collect_official_availability([EVENT], props, lambda: CAPTURED, pages.__getitem__)
    assert {r["player_id"]: r["status"] for r in result["availability"]} == {
        "sam": "inactive", "tyler": "active", "mason": "active",
    }
    assert [r["player_id"] for r in result["starters"]] == ["mason"]
    assert len(result["official_articles"]) == 3


def test_rejects_future_edits_unrelated_teams_and_after_kickoff():
    url = LEAGUE_NEWS + "week-12-inactives"
    body = "BRONCOS\nQB Sam Ehlinger\n\nSTEELERS\nLB Cole Holcomb"
    assert parse_game_day_article(url, article("Week 12 inactives", body, "2026-11-27T19:30:00Z"),
                                  EVENT, CAPTURED, None) is None
    unrelated = {**EVENT, "home": {"alias": "BUF"}}
    assert parse_game_day_article(url, article("Week 12 inactives", body),
                                  unrelated, CAPTURED, None) is None
    assert parse_game_day_article(url, article("Week 12 inactives", body), EVENT,
                                  CAPTURED.replace(hour=20), None) is None



def test_rejects_old_articles_and_hypothetical_starters():
    url = CLUB_NEWS["PIT"] + "week-12-inactives"
    title = "Steelers inactives vs. Broncos"
    old = article(title, "The Steelers head into today's game with Mason Rudolph starting at quarterback.")
    old = old.replace("2026-11-27T18:30:00Z", "2026-11-26T18:30:00Z")
    assert parse_game_day_article(url, old, EVENT, CAPTURED, "PIT") is None
    hypothetical = article(title, "If they go with Mason Rudolph starting at quarterback, the plan changes.")
    assert parse_game_day_article(url, hypothetical, EVENT, CAPTURED, "PIT") is None
