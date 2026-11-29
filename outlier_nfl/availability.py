"""Point-in-time official availability and Outlier injury receipts."""

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from outlier_nfl.run_context import try_parse_utc


def official_game_day_status(
    evidence: Mapping[str, Any], candidate: Mapping[str, Any], decision: datetime,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Resolve explicit, dated official decisions for this player and game."""
    player_id = candidate.get("player_id")
    if not player_id:
        return None, []
    kickoff = try_parse_utc(candidate.get("event_starts_at"))
    matching = []
    for row in evidence.get("availability", []):
        if not isinstance(row, dict) or row.get("kind") != "official_game_day":
            continue
        if any(row.get(k) != candidate.get(k) for k in ("event_id", "team", "player_id")):
            continue
        source = row.get("source")
        if not isinstance(source, str) or not source.startswith("https://"):
            continue
        try:
            host = urlsplit(source).hostname
        except ValueError:
            continue
        # NFL sites and official club sites are accepted via operator attestation.
        # Club sites may use their own domains, so include them explicitly in the input.
        source_team = row.get("source_team")
        if not (host in {"nfl.com", "www.nfl.com", "amp.nfl.com"}
                or (host and source_team == candidate.get("team")
                    and row.get("source_type") == "official_club")):
            continue
        published = try_parse_utc(row.get("published_at"))
        captured = try_parse_utc(row.get("observed_at"))
        expires = try_parse_utc(row.get("expires_at"))
        if not (kickoff and published and captured and expires
                and decision - timedelta(hours=24) <= published <= captured <= decision
                and decision < min(kickoff, expires)):
            continue
        if row.get("status") in ("active", "inactive"):
            matching.append(row)
    if not matching:
        return None, []
    # Conflicting final sources for the same game remain a hold, even when their
    # publication timestamps differ. A weekly designation is not a final source.
    statuses = {row["status"] for row in matching}
    return (next(iter(statuses)) if len(statuses) == 1 else "conflict"), matching


def capture_outlier_injuries(
    events: list[dict[str, Any]],
    fetch: Callable[[str], dict[str, Any]],
    clock: Callable[[], datetime],
) -> list[dict[str, Any]]:
    """Fetch the two team injury feeds once each for upcoming, scoped events."""
    teams: dict[str, list[str]] = {}
    started = clock()
    for event in events:
        kickoff = try_parse_utc(event.get("scheduledTime") or event.get("startTime"))
        event_id = event.get("eventId") or event.get("id")
        if not kickoff or kickoff <= started or not event_id:
            continue
        for side in ("home", "away"):
            team = event.get(side)
            if isinstance(team, dict) and team.get("teamId"):
                teams.setdefault(str(team["teamId"]), []).append(str(event_id))

    records = []
    for team_id, event_ids in teams.items():
        record: dict[str, Any] = {
            "source": "outlier_team_injuries", "team_id": team_id, "event_ids": event_ids,
        }
        try:
            payload = fetch(team_id)
        except Exception as exc:
            record.update(status="unavailable", error_type=type(exc).__name__)
        else:
            if (isinstance(payload, dict) and payload.get("teamId") == team_id
                    and isinstance(payload.get("players"), list)):
                record.update(status="available", payload=payload)
            else:
                record.update(status="invalid")
        record["observed_at"] = clock().isoformat()
        records.append(record)
    return records


def outlier_injury_status(
    evidence: Mapping[str, Any], candidate: Mapping[str, Any], decision: datetime,
) -> dict[str, Any] | None:
    """Return the latest eligible injury update for an exact event and player."""
    player_id = candidate.get("player_id")
    if not player_id:
        return None
    latest = None
    latest_time = None
    for record in evidence.get("outlier_injuries", []):
        if not isinstance(record, dict) or record.get("status") != "available":
            continue
        captured = try_parse_utc(record.get("observed_at"))
        if not captured or captured > decision or candidate.get("event_id") not in (record.get("event_ids") or ()):
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        for player in payload.get("players") or ():
            if not isinstance(player, dict) or player.get("playerId") != player_id:
                continue
            injury = player.get("injury")
            if not isinstance(injury, dict):
                continue
            updated = try_parse_utc(injury.get("lastUpdated"))
            status = injury.get("status")
            if (isinstance(status, str) and updated
                    and decision - timedelta(hours=24) <= updated <= captured
                    and (latest_time is None or updated > latest_time)):
                latest_time = updated
                latest = {
                    "status": status.casefold(), "published_at": updated.isoformat(),
                    "observed_at": record["observed_at"], "source": record["source"],
                }
    return latest
