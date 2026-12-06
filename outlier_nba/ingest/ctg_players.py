"""CTG per-player stats from the NBA Drive hub, and who absorbs a missing player's usage.

Reads ``PLAYERS_<date>.json`` (read-only). Each row has usage %, assist %, turnover %, minutes and
games. ``usage_shift`` assumes active players absorb a freed share of team possessions in
proportion to the share they already use. That is a shadow assumption, not a fitted effect.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from outlier_nba.identity import name_key
from outlier_nba.ingest.ctg_hubfiles import newest_by_team, num

PLAYERS_GLOBS = (
    "TEAMS/*/CLEANINGdaGLASS/PLAYERS_*.json",
    "Current_Matchups/CLEANING_THE_GLASS/*/CLEANINGdaGLASS/PLAYERS_*.json",
)
TAB = "offensive_overview"
_FLOOR_MINUTES = 48.0


class PlayersRejected(ValueError):
    """The file is not a usable per-team player stats table."""


@dataclass(frozen=True)
class PlayerRow:
    player: str
    key: str
    pos: str
    gp: int
    gs: int
    minutes: float
    mpg: float
    usage: float
    ast_pct: float | None
    tov_pct: float | None


@dataclass(frozen=True)
class Absorber:
    player: str
    usage_before: float
    usage_after: float
    team_share_gain: float


@dataclass(frozen=True)
class UsageShift:
    freed: float  # team possession share, in percentage points
    absorbers: tuple[Absorber, ...] = ()


def find_players_files(root: Path) -> dict[str, Path]:
    return newest_by_team(root, PLAYERS_GLOBS)


def _rows(doc: dict[str, Any]) -> list[dict[str, Any]]:
    scoped = (doc.get("season_views") or {}).get("regular_season") or {}
    rows = scoped.get(TAB) if isinstance(scoped, dict) else None
    rows = rows if rows is not None else doc.get(TAB)
    return [r for r in rows or [] if isinstance(r, dict)]


def load_players(path: Path, team_id: int | None = None) -> list[PlayerRow]:
    """Per-player rows from one team's PLAYERS file; rejects rows from another team's page."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PlayersRejected(f"unreadable players file {path}: {exc}") from exc
    return parse_players(doc if isinstance(doc, dict) else {}, path, team_id)


def parse_players(
    doc: dict[str, Any], path: Path, team_id: int | None = None
) -> list[PlayerRow]:
    """Parse an already loaded export so additional tabs share the same snapshot."""
    team_id = team_id if team_id is not None else doc.get("team_id")
    raw = _rows(doc)
    if not raw:
        raise PlayersRejected(f"{path} has no player rows")
    marker = f"/stats/team/{team_id}/"
    if any(marker not in str(r.get("ctg_source_url") or "") for r in raw):
        raise PlayersRejected(f"{path} holds rows scraped from a team other than {team_id}")
    rows = []
    for r in raw:
        minutes, mpg, usage = num(r.get("MIN")), num(r.get("MPG")), num(r.get("Usage #"))
        if r.get("Player") and minutes and mpg and usage is not None:
            rows.append(
                PlayerRow(
                    str(r["Player"]), name_key(r["Player"]), str(r.get("Pos") or ""),
                    int(num(r.get("GP")) or 0), int(num(r.get("GS")) or 0),
                    minutes, mpg, usage, num(r.get("AST% #")), num(r.get("TOV% #")),
                )
            )  # fmt: skip
    if not rows:
        raise PlayersRejected(f"{path} has no rows with minutes and usage")
    return rows


def _weight(row: PlayerRow) -> float:
    """Share of team possessions a player uses: usage while on the floor, times floor time."""
    return row.usage * row.mpg / _FLOOR_MINUTES


def usage_shift(rows: list[PlayerRow], absent: dict[str, float]) -> UsageShift | None:
    """Freed team possession share and how active players absorb it.

    ``absent`` maps a name key to the weight of his absence (1.0 ruled out, 0.5 doubtful-ish).
    The freed share is split among the *other* players in proportion to their own share.
    ``None`` when every absent player is missing from the table.
    """
    if absent and not any(r.key in absent for r in rows):
        return None
    freed = sum(_weight(r) * absent[r.key] for r in rows if r.key in absent)
    active = [r for r in rows if r.key not in absent]
    total = sum(_weight(r) for r in active)
    if freed <= 0 or total <= 0:
        return UsageShift(0.0, ())
    out = []
    for r in active:
        gain = freed * _weight(r) / total
        after = r.usage + gain / (r.mpg / _FLOOR_MINUTES)
        out.append(Absorber(r.player, r.usage, after, gain))
    return UsageShift(freed, tuple(sorted(out, key=lambda a: a.team_share_gain, reverse=True)))
