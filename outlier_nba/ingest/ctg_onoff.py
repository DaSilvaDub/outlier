"""CTG player on/off from the NBA Drive hub, turned into a shadow injury-impact number.

``nba-props-pipeline`` writes ``ONOFF_<date>.json`` per team. Each row holds a player's minutes and
``Diff #``, the team's net rating (points per 100 possessions) with him on the floor minus off. This
module only reads those files (never writes the hub) and turns a team's fresh injury listings into
an expected change in team net rating. Nothing here moves a bet; it is shadow data.

Early-season samples are noisy (a 40-minute sample can read -25), so the diff is shrunk toward zero
by minutes, then scaled by the share of team minutes the player plays.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from outlier_nba.identity import name_key
from outlier_nba.ingest import ctg_players
from outlier_nba.ingest.ctg_hubfiles import newest_by_team, num
from outlier_nba.ingest.espn_slate import InjuryNote

# Same two hub layouts as ctg_hub.GAMELOG_GLOBS (the exporter moved to Current_Matchups in 2026).
ONOFF_GLOBS = (
    "TEAMS/*/CLEANINGdaGLASS/ONOFF_*.json",
    "Current_Matchups/CLEANING_THE_GLASS/*/CLEANINGdaGLASS/ONOFF_*.json",
)
# Last season's file, written by the exporter's ``--season 2025``. The prefix keeps it out of the
# ONOFF_*.json globs above, so the current-season reader never mistakes it for this year.
PRIOR_ONOFF_GLOBS = (
    "TEAMS/*/CLEANINGdaGLASS/SEASON*_ONOFF_*.json",
    "Current_Matchups/CLEANING_THE_GLASS/*/CLEANINGdaGLASS/SEASON*_ONOFF_*.json",
)
SHRINK_MINUTES = 500.0  # minutes of evidence that earn half weight: diff * m / (m + 500)
# How much of a listed absence to count: ruled out, then the uncertain statuses.
STATUS_WEIGHT = {"Out": 1.0, "Doubtful": 0.75, "Questionable": 0.5, "Day-To-Day": 0.5}
_TEAM_URL = "/stats/team/{team_id}/"


class OnOffRejected(ValueError):
    """The file is not a usable per-team player on/off table."""


@dataclass(frozen=True)
class OnOffRow:
    player: str
    key: str
    minutes: float
    diff: float


@dataclass(frozen=True)
class PlayerImpact:
    player: str
    status: str
    weight: float
    shrunk_diff: float
    minute_share: float
    net_rating_change: float
    prior_minutes: float = 0.0  # last season's minutes behind the prior; 0 when none was used


@dataclass(frozen=True)
class InjuryImpact:
    """Expected team net rating change from fresh absences; ``None`` means no on/off data."""

    net_rating_change: float | None
    players: tuple[PlayerImpact, ...] = ()
    unmatched: list[str] | None = None


def _four_factor_rows(doc: dict[str, Any]) -> list[dict[str, Any]]:
    scoped = (doc.get("season_views") or {}).get("regular_season") or {}
    rows = scoped.get("four_factors") if isinstance(scoped, dict) else None
    rows = rows if rows is not None else doc.get("four_factors")
    return [r for r in rows or [] if isinstance(r, dict)]


def load_onoff(path: Path, team_id: int | None = None) -> list[OnOffRow]:
    """Per-player rows from one team's ONOFF file; rejects a table for the wrong team.

    ``team_id`` defaults to the id the file itself claims, so a file whose rows were scraped from
    another team's page (the free-preview Toronto page) is rejected either way.
    """
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OnOffRejected(f"unreadable on/off file {path}: {exc}") from exc
    doc = doc if isinstance(doc, dict) else {}
    team_id = team_id if team_id is not None else doc.get("team_id")
    raw = _four_factor_rows(doc)
    if not raw:
        raise OnOffRejected(f"{path} has no player rows")
    marker = _TEAM_URL.format(team_id=team_id)
    if any(marker not in str(r.get("ctg_source_url") or "") for r in raw):
        raise OnOffRejected(f"{path} holds rows scraped from a team other than {team_id}")
    rows = []
    for r in raw:
        minutes, diff = num(r.get("MIN")), num(r.get("Diff #"))
        if r.get("Player") and minutes and diff is not None:
            rows.append(OnOffRow(str(r["Player"]), name_key(r["Player"]), minutes, diff))
    if not rows:
        raise OnOffRejected(f"{path} has no rows with minutes and an on/off diff")
    return rows


def find_onoff_files(root: Path) -> dict[str, Path]:
    """Newest ONOFF file per team tricode, from both hub layouts (read-only)."""
    return newest_by_team(root, ONOFF_GLOBS)


def find_prior_onoff_files(root: Path) -> dict[str, Path]:
    """Newest last-season ONOFF file per team tricode (``SEASON<year>_ONOFF_*``)."""
    return newest_by_team(root, PRIOR_ONOFF_GLOBS)


def shrunk_diff(minutes: float, diff: float) -> float:
    """The on/off diff scaled by ``m / (m + SHRINK_MINUTES)``: never larger than the raw value."""
    return diff * minutes / (minutes + SHRINK_MINUTES)


def blended_diff(
    minutes: float,
    diff: float,
    prior_minutes: float = 0.0,
    prior_diff: float | None = None,
) -> float:
    """This season's on/off diff shrunk toward last season's, itself shrunk toward zero.

    ``(m * diff + K * prior_mean) / (m + K)`` with ``prior_mean = shrunk_diff(prior)``. With no
    prior the mean is zero and this equals ``shrunk_diff``. A long prior outweighs a short sample.
    """
    prior_mean = shrunk_diff(prior_minutes, prior_diff) if prior_diff is not None else 0.0
    return (minutes * diff + SHRINK_MINUTES * prior_mean) / (minutes + SHRINK_MINUTES)


def minute_shares(rows: list[OnOffRow]) -> dict[str, float]:
    """Each player's minutes over team minutes (roster minutes / 5)."""
    team_minutes = sum(r.minutes for r in rows) / 5
    return {r.key: r.minutes / team_minutes for r in rows}


def injury_impact(
    rows: list[OnOffRow] | None,
    notes: list[InjuryNote] | tuple[InjuryNote, ...],
    *,
    now: datetime,
    fresh_hours: float,
    prior_rows: list[OnOffRow] | None = None,
) -> InjuryImpact:
    """Expected team net rating change (points/100) from fresh absences.

    A player's loss is ``-blended_diff * minute_share * status_weight``, where the diff is shrunk
    toward last season's (``prior_rows``) when he has one. Only fresh listings count
    (older absences are already in recent results). Players with no on/off row are listed in
    ``unmatched`` rather than guessed; with no team data at all the answer is ``None``.
    """
    if not rows:
        return InjuryImpact(None, (), [])
    by_key = {r.key: r for r in rows}
    prior_by_key = {r.key: r for r in prior_rows or []}
    shares = minute_shares(rows)
    players: list[PlayerImpact] = []
    unmatched: list[str] = []
    for note in notes:
        if not note.is_fresh(now, fresh_hours):
            continue
        row = by_key.get(name_key(note.player))
        if row is None:
            unmatched.append(note.player)
            continue
        weight = STATUS_WEIGHT.get(note.status, 0.0)
        share = min(shares[row.key], 1.0)
        prior = prior_by_key.get(row.key)
        shrunk = blended_diff(
            row.minutes, row.diff, prior.minutes if prior else 0.0, prior.diff if prior else None
        )
        players.append(
            PlayerImpact(
                note.player, note.status, weight, shrunk, share, -shrunk * share * weight,
                prior.minutes if prior else 0.0,
            )
        )  # fmt: skip
    total = sum(p.net_rating_change for p in players)
    return InjuryImpact(total, tuple(players), unmatched)


def _usage_shift(path: Path | None, absent: dict[str, float]) -> dict[str, Any] | None:
    """Freed usage and the top three absorbers, or ``None`` when no valid players file exists."""
    if path is None or not absent:
        return None
    try:
        shift = ctg_players.usage_shift(ctg_players.load_players(path), absent)
    except ctg_players.PlayersRejected:
        return None
    return {
        "freed": shift.freed,
        "absorbers": [a.__dict__ for a in shift.absorbers[:3]],
        "file": path.name,
    }


def _load_prior(path: Path | None) -> tuple[list[OnOffRow] | None, str | None]:
    """Last season's rows and file name; a missing or rejected file means no prior, not an error."""
    if path is None:
        return None, None
    try:
        return load_onoff(path), path.name
    except OnOffRejected:
        return None, None


def slate_receipt(
    root: Path,
    injuries: dict[str, Any],
    *,
    now: datetime,
    fresh_hours: float,
) -> dict[str, Any]:
    """Shadow receipt: per slate team, the on/off injury impact or the reason there is none."""
    files = find_onoff_files(root)
    prior_files = find_prior_onoff_files(root)
    players_files = ctg_players.find_players_files(root)
    teams: dict[str, Any] = {}
    for code, notes in injuries.items():
        entry: dict[str, Any] = {"net_rating_change": None, "players": [], "unmatched": []}
        path = files.get(code)
        if path is None:
            entry["reason"] = "no on/off file in the hub"
        else:
            prior_rows, prior_name = _load_prior(prior_files.get(code))
            try:
                impact = injury_impact(
                    load_onoff(path), notes, now=now, fresh_hours=fresh_hours,
                    prior_rows=prior_rows,
                )  # fmt: skip
            except OnOffRejected as exc:
                entry["reason"] = str(exc)
            else:
                entry.update(
                    net_rating_change=impact.net_rating_change,
                    players=[p.__dict__ for p in impact.players],
                    unmatched=impact.unmatched or [],
                    file=path.name,
                    prior_file=prior_name,
                )
                entry["usage_shift"] = _usage_shift(
                    players_files.get(code), {name_key(p.player): p.weight for p in impact.players}
                )
        teams[code] = entry
    return {"source": "ctg_onoff_shadow", "shrink_minutes": SHRINK_MINUTES, "prior": "last_season_onoff", "teams": teams}
