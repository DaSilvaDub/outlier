from datetime import datetime, timezone

from outlier_nfl.availability import (
    capture_outlier_injuries,
    official_game_day_status,
    outlier_injury_status,
)

DECISION = datetime(2026, 11, 27, 19, 45, tzinfo=timezone.utc)
KICKOFF = "2026-11-27T20:00:00Z"
BADIE = {"player_id": "badie", "event_id": "den-pit", "team": "DEN",
         "event_starts_at": KICKOFF}


def test_badie_final_activation_and_unresolved_conflict():
    row = {
        **BADIE, "status": "active", "kind": "official_game_day",
        "source": "https://www.denverbroncos.com/news/broncos-announce-inactives-for-black-friday-game-vs-steelers",
        "source_type": "official_club", "source_team": "DEN",
        "published_at": "2026-11-27T18:32:00Z",
        "observed_at": "2026-11-27T18:35:00Z", "expires_at": KICKOFF,
    }
    evidence = {"availability": [{**row, "kind": "weekly", "status": "questionable"}, row]}
    assert official_game_day_status(evidence, BADIE, DECISION) == ("active", [row])
    assert official_game_day_status(evidence, {**BADIE, "player_id": "other"}, DECISION) == (None, [])
    evidence["availability"].append({**row, "status": "inactive"})
    assert official_game_day_status(evidence, BADIE, DECISION)[0] == "conflict"


def test_outlier_capture_is_scoped_and_missing_injury_does_not_confirm_active():
    calls = []

    def fetch(team):
        calls.append(team)
        players = [] if team == "pit" else [{
            "playerId": "badie", "injury": {
                "status": "Questionable", "lastUpdated": "2026-11-27T00:00:00Z",
            },
        }]
        return {"teamId": team, "players": players}

    event = {"eventId": "den-pit", "scheduledTime": KICKOFF,
             "away": {"teamId": "den"}, "home": {"teamId": "pit"}}
    evidence = {"outlier_injuries": capture_outlier_injuries(
        [event, {**event, "eventId": "closed", "scheduledTime": "2026-11-27T13:00:00Z"}],
        fetch, lambda: DECISION,
    )}
    assert calls == ["pit", "den"]
    injury = outlier_injury_status(evidence, BADIE, DECISION)
    assert injury is not None and injury["status"] == "questionable"
    assert official_game_day_status(evidence, BADIE, DECISION) == (None, [])
    assert outlier_injury_status(evidence, {**BADIE, "event_id": "closed"}, DECISION) is None
