"""Outlier team injuries as ranked ``InjuryNote`` listings for the slate's F10 gate.

ESPN lists a fresh Out/Day-To-Day entry for nearly every team every night, with no sense of who
the player is. Outlier's injuries payload ranks each player with ``priority`` (1 = star), which is
the impact input F10 needs. This module only fetches and shapes that data; the gate lives in
``slate_report``. An Outlier failure never loosens F10: a team whose fetch fails keeps its ESPN
listings, which carry no rank and therefore block as before. A blocking status with no
parseable timestamp is that same failure: the listing cannot be judged fresh, so it must not
replace ESPN.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from outlier_nba.identity import resolve_team
from outlier_nba.ingest.espn_slate import BLOCKING_STATUSES, InjuryNote
from outlier_nba.outlier_feeds import OUT_STATUSES

LEAGUE = "NBA"
# Outlier spellings mapped onto the statuses F10 recognises.
_STATUS_ALIASES = {
    "game time decision": "Questionable",
    "day to day": "Day-To-Day",
    **{status.lower(): status for status in BLOCKING_STATUSES},
}


class InjuryClient(Protocol):
    def fetch_team_injuries(self, league: str, team_id: str) -> Mapping[str, Any]: ...


def team_ids_from_schedule(schedule: Mapping[str, Any]) -> dict[str, str]:
    """Outlier team ids keyed by canonical tricode, for the teams on the schedule."""
    out: dict[str, str] = {}
    for event in schedule.get("events") or []:
        for side in ("home", "away"):
            team = event.get(side) or {}
            code = resolve_team(team.get("alias"))
            if code and team.get("teamId"):
                out[code] = str(team["teamId"])
    return out


def _status(raw: Any) -> str:
    text = str(raw or "").strip()
    if text.lower() in OUT_STATUSES:  # out for season, injured reserve, suspended: all ruled out
        return "Out"
    return _STATUS_ALIASES.get(text.lower(), text)


def _instant(raw: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _priority(raw: Any) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


class MalformedInjuries(ValueError):
    """The response proves nothing, so the team keeps its ESPN listings."""


def _parse_players(payload: Mapping[str, Any]) -> list[InjuryNote]:
    players = payload.get("players")
    if not isinstance(players, list) or not all(isinstance(p, Mapping) for p in players):
        raise MalformedInjuries("players is missing or not a list of objects")
    notes = [_note(p) for p in players]
    if any(note.reported is None and note.status in BLOCKING_STATUSES for note in notes):
        raise MalformedInjuries("blocking status without a parseable timestamp")
    return notes


def _note(player: Mapping[str, Any]) -> InjuryNote:
    injury = player.get("injury") or {}
    name = f"{player.get('firstName') or ''} {player.get('lastName') or ''}".strip()
    return InjuryNote(
        player=name,
        status=_status(injury.get("status")),
        reported=_instant(injury.get("lastUpdated")),
        note=str(injury.get("injury") or ""),
        priority=_priority(player.get("priority")),
    )


def fetch_injury_notes(
    client: InjuryClient, team_ids: Mapping[str, str]
) -> tuple[dict[str, list[InjuryNote]], list[str]]:
    """``(notes by tricode, tricodes whose fetch failed)``; a failed team is left out."""
    notes: dict[str, list[InjuryNote]] = {}
    failed: list[str] = []
    for code, team_id in team_ids.items():
        try:
            notes[code] = _parse_players(client.fetch_team_injuries(LEAGUE, team_id))
        except Exception:  # a failed or malformed answer must not clear ESPN's listings
            failed.append(code)
    return notes, failed


def merge_injuries(
    espn: Mapping[str, Sequence[InjuryNote]], outlier: Mapping[str, Sequence[InjuryNote]]
) -> dict[str, list[InjuryNote]]:
    """Outlier's listings for each team it answered (even with none), ESPN's for the rest."""
    merged = {code: list(notes) for code, notes in espn.items()}
    for code, notes in outlier.items():
        merged[code] = list(notes)
    return merged
