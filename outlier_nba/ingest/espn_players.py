"""ESPN per-player box scores: who played, how long, and who did not play.

The team-level store (``espn.py``) keeps only each team's line. A backtest of any injury input
needs to know which players were missing from each game, so this module keeps every player's line,
including the players listed as did-not-play. ESPN's ``reason`` text is stored as given; it is not
an injury report (it reads "COACH'S DECISION" even for players who played), so a did-not-play row
means "was not used", not "was hurt".

Fetching reuses ``espn``'s throttle, error types and cache. Player boxes live in their own cache
kind (``playerbox/``) and their own SQLite file, so they never touch the games store.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import astuple, dataclass, fields
from pathlib import Path
from typing import Any

import structlog

from outlier_nba.identity import resolve_team
from outlier_nba.ingest import espn

logger = structlog.get_logger("outlier_nba.espn_players")

_SHOOTING = {
    "fieldGoalsMade-fieldGoalsAttempted": ("fgm", "fga"),
    "threePointFieldGoalsMade-threePointFieldGoalsAttempted": ("fg3m", "fg3a"),
    "freeThrowsMade-freeThrowsAttempted": ("ftm", "fta"),
}
_COUNTING = {
    "minutes": "minutes", "points": "pts", "rebounds": "reb", "assists": "ast",
    "turnovers": "tov", "steals": "stl", "blocks": "blk", "offensiveRebounds": "oreb",
    "defensiveRebounds": "dreb", "fouls": "pf", "plusMinus": "plus_minus",
}  # fmt: skip


@dataclass(frozen=True)
class PlayerBox:
    game_id: str
    team: str
    athlete_id: str
    name: str
    position: str
    starter: bool
    played: bool
    reason: str
    minutes: int | None = None
    pts: int | None = None
    fgm: int | None = None
    fga: int | None = None
    fg3m: int | None = None
    fg3a: int | None = None
    ftm: int | None = None
    fta: int | None = None
    reb: int | None = None
    ast: int | None = None
    tov: int | None = None
    stl: int | None = None
    blk: int | None = None
    oreb: int | None = None
    dreb: int | None = None
    pf: int | None = None
    plus_minus: int | None = None


def _made_att(value: Any) -> tuple[int | None, int | None]:
    parts = str(value or "").split("-")
    if len(parts) != 2:
        return None, None
    return espn._int(parts[0]), espn._int(parts[1])


def _stat_values(keys: list[str], stats: list[Any]) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    for key, raw in zip(keys, stats, strict=False):
        if key in _SHOOTING:
            made, att = _made_att(raw)
            out[_SHOOTING[key][0]], out[_SHOOTING[key][1]] = made, att
        elif key in _COUNTING:
            out[_COUNTING[key]] = espn._int(raw)
    return out


def parse_player_boxes(payload: Mapping[str, Any], game_id: str | None = None) -> list[PlayerBox]:
    """One row per listed player. A team whose abbreviation does not resolve is skipped."""
    gid = str(game_id or (payload.get("header") or {}).get("id") or "")
    rows: list[PlayerBox] = []
    for block in (payload.get("boxscore") or {}).get("players") or []:
        team = resolve_team(((block.get("team") or {}).get("abbreviation")))
        if team is None:
            continue
        for group in block.get("statistics") or []:
            keys = [str(k) for k in group.get("keys") or []]
            for entry in group.get("athletes") or []:
                athlete = entry.get("athlete") or {}
                if not athlete.get("id"):
                    continue
                dnp = bool(entry.get("didNotPlay"))
                values = {} if dnp else _stat_values(keys, entry.get("stats") or [])
                rows.append(
                    PlayerBox(
                        game_id=gid,
                        team=team,
                        athlete_id=str(athlete["id"]),
                        name=str(athlete.get("displayName") or ""),
                        position=str((athlete.get("position") or {}).get("abbreviation") or ""),
                        starter=bool(entry.get("starter")),
                        played=not dnp,
                        reason=str(entry.get("reason") or ""),
                        **values,
                    )
                )
    return rows


# ------------------------------------------------------------------ fetch + pending


def fetch_player_boxes(
    game_ids: Iterable[str],
    cache: espn.EspnCache,
    fetch: espn.Fetcher,
    throttle: espn.Throttle,
) -> int:
    """Fetch and cache every uncached game; returns requests made. A 403/429 propagates."""
    made = 0
    for game_id in game_ids:
        if cache.get_player_box(game_id) is not None:
            continue
        try:
            payload = fetch(f"{espn.ESPN_BASE}/summary?event={game_id}")
        except espn.NotFoundError:
            payload = {}  # cached as "no box score" so it is reported once, not retried forever
        cache.put_player_box(game_id, payload)
        made += 1
        throttle.wait()
    return made


def _final_games(cache: espn.EspnCache, season: str | None) -> list[espn.GameRow]:
    games: list[espn.GameRow] = []
    for day in cache.scoreboard_days():
        day_games, _gaps = espn.parse_scoreboard(cache.get_scoreboard(day) or {})
        games.extend(g for g in day_games if season is None or g.season == season)
    return games


def pending_player_box_ids(cache: espn.EspnCache, season: str | None = None) -> list[str]:
    """Final games (from cached scoreboards) whose player box is not cached yet."""
    have = cache.player_box_ids()
    return [g.game_id for g in _final_games(cache, season) if g.game_id not in have]


def missing_boxes(cache: espn.EspnCache, season: str | None = None) -> list[str]:
    """Final games ESPN answered for with no player lines (cached, but nothing to store)."""
    out = []
    for g in _final_games(cache, season):
        box = cache.get_player_box(g.game_id)
        if box is not None and not parse_player_boxes(box, g.game_id):
            out.append(g.game_id)
    return sorted(out)


# ------------------------------------------------------------------ store

_BOX_COLS = [f.name for f in fields(PlayerBox)]
_GAME_COLS = ["season", "season_type", "start_utc", "home", "away"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS player_games (
    game_id TEXT NOT NULL, athlete_id TEXT NOT NULL,
    season TEXT NOT NULL, season_type INTEGER NOT NULL, start_utc TEXT NOT NULL,
    home TEXT NOT NULL, away TEXT NOT NULL,
    team TEXT NOT NULL, name TEXT NOT NULL, position TEXT NOT NULL,
    starter INTEGER NOT NULL, played INTEGER NOT NULL, reason TEXT NOT NULL,
    minutes INTEGER, pts INTEGER, fgm INTEGER, fga INTEGER, fg3m INTEGER, fg3a INTEGER,
    ftm INTEGER, fta INTEGER, reb INTEGER, ast INTEGER, tov INTEGER, stl INTEGER, blk INTEGER,
    oreb INTEGER, dreb INTEGER, pf INTEGER, plus_minus INTEGER,
    PRIMARY KEY (game_id, athlete_id)
);
CREATE INDEX IF NOT EXISTS player_games_team ON player_games (team, start_utc);
"""


def _insert_sql() -> str:
    # column order matches _row_values below
    cols = ["game_id", "athlete_id", *_GAME_COLS, "team", *_BOX_COLS[3:]]
    return (
        f"INSERT OR REPLACE INTO player_games ({', '.join(cols)}) "
        f"VALUES ({', '.join('?' * len(cols))})"
    )


def _row_values(box: PlayerBox, game: espn.GameRow) -> tuple[Any, ...]:
    values = dict(zip(_BOX_COLS, astuple(box), strict=True))
    values["starter"], values["played"] = int(box.starter), int(box.played)
    game_part = (
        game.season, game.season_type, game.start_utc.isoformat(), game.home, game.away
    )
    rest = [values[c] for c in _BOX_COLS[3:]]
    return (box.game_id, box.athlete_id, *game_part, box.team, *rest)


def build_player_store(
    cache: espn.EspnCache, db_path: Path, season: str | None = None
) -> dict[str, int]:
    """Upsert every cached player box into ``player_games``; safe to run again (replaces a game).

    Returns the games and player rows written by this call.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    games = players = 0
    try:
        conn.executescript(SCHEMA)
        with conn:
            for game in _final_games(cache, season):
                box = cache.get_player_box(game.game_id)
                rows = parse_player_boxes(box or {}, game.game_id)
                if not rows:
                    continue
                conn.execute("DELETE FROM player_games WHERE game_id = ?", (game.game_id,))
                conn.executemany(_insert_sql(), [_row_values(r, game) for r in rows])
                games += 1
                players += len(rows)
    finally:
        conn.close()
    logger.info("espn_player_store_built", games=games, players=players, path=str(db_path))
    return {"games": games, "players": players}


def store_counts(db_path: Path) -> dict[str, int]:
    conn = sqlite3.connect(db_path)
    try:
        games, players = conn.execute(
            "SELECT COUNT(DISTINCT game_id), COUNT(*) FROM player_games"
        ).fetchone()
    finally:
        conn.close()
    return {"games": int(games), "players": int(players)}


def did_not_play(
    db_path: Path, *, team: str | None = None, season: str | None = None
) -> list[dict[str, Any]]:
    """Players listed but not used, oldest game first. See the module note on what that means."""
    if not Path(db_path).exists():
        return []
    where, args = ["played = 0"], []
    if team:
        where.append("team = ?")
        args.append(team)
    if season:
        where.append("season = ?")
        args.append(season)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(
            f"SELECT * FROM player_games WHERE {' AND '.join(where)} ORDER BY start_utc, name",
            args,
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()
