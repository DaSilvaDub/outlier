"""Pregame player history from final ESPN games, with opt-in team-only cache upgrades."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from outlier_nba import data_dirs
from outlier_nba.identity import resolve_team
from outlier_nba.ingest import espn
from outlier_nba.ratings.possessions import ET, team_possessions


@dataclass(frozen=True)
class PlayerGame:
    game_id: str
    game_date: str
    player_id: str
    name: str
    team: str
    minutes: float
    pts: int
    reb: int
    ast: int
    fg3m: int
    possessions: float | None


def _games(cache: espn.EspnCache, slate_date: str, lookback_days: int) -> list[espn.GameRow]:
    end = date.fromisoformat(slate_date)
    if lookback_days < 1:
        raise ValueError("lookback_days must be positive")
    start = end - timedelta(days=lookback_days)
    games = {}
    for offset in range(lookback_days):
        day = (start + timedelta(days=offset)).strftime("%Y%m%d")
        rows, _ = espn.parse_scoreboard(cache.get_scoreboard(day) or {})
        for game in rows:
            if game.game_id.isdecimal() and start <= game.start_utc.astimezone(ET).date() < end:
                games[game.game_id] = game
    return sorted(games.values(), key=lambda g: (g.start_utc, g.game_id))


def _pace(summary: dict[str, Any], game: espn.GameRow) -> float | None:
    box = espn.parse_summary_box(summary)
    estimates = []
    for side in ("home", "away"):
        stats = box.get(side, {})
        fields = [stats.get(k) for k in ("fga", "fta", "oreb", "tov")]
        if any(value is None or value < 0 for value in fields):
            return None
        estimates.append(team_possessions(*(float(value) for value in fields if value is not None)))
    # Player rates are per minute. Remove the extra possessions afforded by overtime.
    pace = sum(estimates) / 2 * 48 / (48 + 5 * game.ot_periods)
    return pace if pace > 0 else None


def _line(labels: list[str], stats: list[str]) -> tuple[float, int, int, int, int] | None:
    try:
        values = dict(zip(labels, stats, strict=True))
        whole, _, seconds = str(values["MIN"]).partition(":")
        sec = int(seconds or 0)
        minutes = float(whole) + sec / 60
        pts, reb, ast = (int(values[key]) for key in ("PTS", "REB", "AST"))
        made, attempts = map(int, str(values["3PT"]).split("-"))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not 0 < minutes <= 100 or not 0 <= sec < 60 or min(pts, reb, ast, made) < 0:
        return None
    if made > attempts or 3 * made > pts:
        return None
    return minutes, pts, reb, ast, made


def parse_player_box(game: espn.GameRow, summary: dict[str, Any]) -> list[PlayerGame]:
    """Join by event and team, deduping by athlete ID and excluding conflicting lines."""
    event = (summary.get("header") or {}).get("id")
    if event is not None and str(event) != game.game_id:
        return []
    day = game.start_utc.astimezone(ET).date().isoformat()
    pace = _pace(summary, game)
    rows: dict[str, PlayerGame | None] = {}
    for side in (summary.get("boxscore") or {}).get("players") or []:
        team = resolve_team((side.get("team") or {}).get("abbreviation"))
        if team is None or team not in (game.home, game.away):
            continue
        for section in side.get("statistics") or []:
            labels = section.get("labels") or []
            for entry in section.get("athletes") or []:
                if entry.get("didNotPlay"):
                    continue
                player = entry.get("athlete") or {}
                pid = str(player.get("id") or "").strip()
                name = str(player.get("displayName") or player.get("fullName") or "").strip()
                line = _line(labels, entry.get("stats") or [])
                if not pid or not name or line is None:
                    continue
                row = PlayerGame(game.game_id, day, pid, name, team, *line, pace)
                rows[pid] = row if rows.get(pid, row) == row else None
    return [row for row in rows.values() if row is not None]


def load_player_logs(
    cache_dir: Path, slate_date: str, *, lookback_days: int = 120
) -> list[PlayerGame]:
    """Read-only, oldest first. Possessions are team possessions per 48 minutes."""
    cache = espn.EspnCache(cache_dir)
    return [
        row
        for game in _games(cache, slate_date, lookback_days)
        for row in parse_player_box(game, cache.get_summary(game.game_id) or {})
    ]


def backfill_player_logs(
    cache_dir: Path,
    slate_date: str,
    *,
    lookback_days: int = 120,
    fetch: espn.Fetcher = espn.http_fetch,
    throttle: espn.Throttle | None = None,
) -> dict[str, int]:
    """Upgrade old summaries newest first, preserving the team data used by prior fits."""
    cache = espn.EspnCache(cache_dir)
    throttle = throttle or espn.Throttle()
    games = _games(cache, slate_date, lookback_days)
    requested = updated = 0
    for game in reversed(games):
        old = cache.get_summary(game.game_id) or {}
        if parse_player_box(game, old):
            continue
        requested += 1
        try:
            payload = fetch(f"{espn.ESPN_BASE}/summary?event={game.game_id}")
        except espn.NotFoundError:
            throttle.wait()
            continue
        throttle.wait()
        if str((payload.get("header") or {}).get("id")) != game.game_id:
            continue
        if not parse_player_box(game, payload):
            continue
        teams = (old.get("boxscore") or {}).get("teams")
        if teams:
            payload["boxscore"]["teams"] = teams
        cache.put_summary(game.game_id, payload)
        updated += 1
    return {
        "games": len(games),
        "requested": requested,
        "updated": updated,
        "missing": requested - updated,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Backfill player boxes for cached ESPN scoreboards"
    )
    parser.add_argument("--date", required=True, help="Exclusive Eastern slate date YYYY-MM-DD")
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--lookback-days", type=int, default=120)
    args = parser.parse_args()
    result = backfill_player_logs(
        args.cache_dir or data_dirs.espn_cache_dir(), args.date, lookback_days=args.lookback_days
    )
    print(json.dumps(result))
    raise SystemExit(int(not result["games"] or result["missing"] > 0))
