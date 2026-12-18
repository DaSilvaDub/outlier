"""Lineup & minutes-redistribution injury impact model for NBA team simulations.

Augments the CTG on/off shadow receipt with daily starting lineups
(``nba_lineups_YYYY-MM-DD.json``) and recent ESPN player box-score history
(``nba_player_boxes.sqlite3``) so injuries absent from CTG on/off are still
modeled in ``home_net_delta`` / ``away_net_delta`` instead of blindly tripping F10.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from outlier_nba import data_dirs
from outlier_nba.identity import name_key
from outlier_nba.ingest.espn_slate import InjuryNote

_DEFAULT_LINEUPS_DIR = Path(
    r"G:\My Drive\Sports_Analytics\01_Active\NBA_Active\MATCHUP\Starting LineUp"
)
_TEAM_ALIASES = {"SA": "SAS", "NO": "NOP", "GS": "GSW", "NY": "NYK", "UTAH": "UTA", "WSH": "WAS"}
_INJURY_STATUSES = frozenset({"out", "doubtful", "questionable"})


def _norm_team(team: str) -> str:
    t = team.strip().upper()
    return _TEAM_ALIASES.get(t, t)


def _load_starters_by_team(day: str, lineups_path: Path | None) -> dict[str, set[str]]:
    """Return ``{TEAM: {name_key(player), ...}}`` from today's starting lineup JSON."""
    candidates = [lineups_path] if lineups_path is not None else [
        _DEFAULT_LINEUPS_DIR / f"nba_lineups_{day}.json",
        _DEFAULT_LINEUPS_DIR / "nba_lineups.json",
    ]
    for path in candidates:
        if path is None or not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("date") and str(data["date"]) != day:
            continue
        out: dict[str, set[str]] = defaultdict(set)
        for g in data.get("games") or ():
            for team, pos_map in (g.get("lineups") or {}).items():
                t_norm = _norm_team(str(team))
                for info in (pos_map or {}).values():
                    pname = (info.get("standardized_player_name") or info.get("player") or "").strip()
                    if pname:
                        out[t_norm].add(name_key(pname))
        return out
    return {}


def _load_player_impact_stats(db_path: Path) -> dict[str, dict[str, float]]:
    """Return ``{name_key(player): {'n_games', 'avg_min', 'avg_pm', 'avg_ast'}}`` from box scores."""
    if not db_path.exists():
        return {}
    by_player: dict[str, list[tuple[float, float, float]]] = defaultdict(list)
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT name, minutes, plus_minus, ast FROM player_games "
            "WHERE played=1 AND minutes > 0 ORDER BY start_utc DESC"
        )
        for name, minutes, pm, ast in rows:
            by_player[name_key(str(name))].append(
                (float(minutes or 0.0), float(pm or 0.0), float(ast or 0.0))
            )
    except sqlite3.Error:
        return {}
    finally:
        conn.close()

    stats: dict[str, dict[str, float]] = {}
    for pk, vals in by_player.items():
        recent = vals[:20]
        stats[pk] = {
            "n_games": float(len(recent)),
            "avg_min": statistics.mean(m for m, _, _ in recent),
            "avg_pm": statistics.mean(pm for _, pm, _ in recent),
            "avg_ast": statistics.mean(a for _, _, a in recent),
        }
    return stats


def _estimate_ball_handler_pace_delta(avg_min: float, avg_ast: float, n_games: float) -> float:
    """Log-possession pace haircut when a primary ball-handler (>=24m, >=4.5 apg) is out."""
    if n_games < 3 or avg_min < 24.0 or avg_ast < 4.5:
        return 0.0
    shrink = n_games / (n_games + 8.0)
    base = -0.025 - 0.010 * min(1.0, (avg_ast - 4.5) / 3.0)
    return round(max(-0.040, base * shrink), 4)


def _estimate_absence_delta(avg_min: float, avg_pm: float, n_games: float) -> float:
    """Conservative net-rating delta (pts/100) when a player is Out/Doubtful.

    Shrinks raw plus/minus toward a mild positive replacement value (+0.5/100)
    proportional to sample size and scales by minute share (capped to [-4.5, +1.0]).
    """
    shrink = n_games / (n_games + 12.0)
    # Positive avg_pm means team is better with player on court -> absence hurts team (negative delta)
    shrunk_pm = avg_pm * shrink
    min_weight = min(max(avg_min / 36.0, 0.1), 1.1)
    # If a rotation player has negative raw +/- on a weak team, still apply a small -0.35 floor
    # for lost rotation depth unless they are clearly negative impact.
    raw_delta = -0.35 * shrunk_pm * min_weight
    if avg_min >= 20.0 and raw_delta > -0.35:
        raw_delta = -0.35 * min_weight
    return round(max(-4.5, min(1.0, raw_delta)), 2)


def augment_ctg_impact_with_lineups(
    ctg_impact: dict[str, Any],
    injuries: dict[str, list[InjuryNote]],
    *,
    day: str,
    lineups_path: Path | None = None,
    player_boxes_db: Path | None = None,
) -> dict[str, Any]:
    """Augment ``ctg_impact`` with lineup-verified actives and minutes-modeled outs."""
    db_path = player_boxes_db or (data_dirs.data_dir() / "store" / "nba_player_boxes.sqlite3")
    starters_by_team = _load_starters_by_team(day, lineups_path)
    player_stats = _load_player_impact_stats(db_path)

    teams_out: dict[str, Any] = dict((ctg_impact or {}).get("teams") or {})
    for team, notes in injuries.items():
        entry = dict(teams_out.get(team) or {})
        existing_players: list[Any] = list(entry.get("players") or ())
        already_modeled = {
            name_key(str(p["player"]))
            for p in existing_players
            if isinstance(p, dict) and p.get("player")
        }
        base_delta = float(entry.get("net_rating_change") or 0.0)
        added_delta = 0.0
        base_pace_delta = float(entry.get("pace_delta") or 0.0)
        added_pace_delta = 0.0
        team_starters = starters_by_team.get(_norm_team(team), set())

        for n in notes:
            st = str(n.status).strip().lower()
            if st not in _INJURY_STATUSES:
                continue
            pk = name_key(n.player)
            if pk in already_modeled:
                continue

            # Case 1: Questionable player confirmed in daily starting lineup -> modeled active
            if st == "questionable" and pk in team_starters:
                existing_players.append(
                    {
                        "player": n.player,
                        "status": n.status,
                        "source": "lineup_projected_starter",
                        "net_rating_delta": 0.0,
                    }
                )
                already_modeled.add(pk)
                continue

            # Case 2: Player has recent box-score history -> model minutes/impact delta
            pstat = player_stats.get(pk)
            if pstat and pstat["n_games"] >= 3:
                delta = _estimate_absence_delta(pstat["avg_min"], pstat["avg_pm"], pstat["n_games"])
                p_delta = _estimate_ball_handler_pace_delta(
                    pstat["avg_min"], pstat["avg_ast"], pstat["n_games"]
                )
                if st == "questionable":
                    delta = round(delta * 0.5, 2)
                    p_delta = round(p_delta * 0.5, 4)
                added_delta += delta
                added_pace_delta += p_delta
                p_entry: dict[str, Any] = {
                    "player": n.player,
                    "status": n.status,
                    "source": "lineup_minutes_model",
                    "avg_minutes": round(pstat["avg_min"], 1),
                    "net_rating_delta": delta,
                }
                if p_delta != 0.0:
                    p_entry["pace_delta"] = p_delta
                existing_players.append(p_entry)
                already_modeled.add(pk)

        total_delta = round(max(-6.5, min(6.5, base_delta + added_delta)), 2)
        total_pace_delta = round(max(-0.05, min(0.0, base_pace_delta + added_pace_delta)), 4)
        entry["players"] = existing_players
        entry["net_rating_change"] = total_delta
        entry["pace_delta"] = total_pace_delta
        teams_out[team] = entry

    out = dict(ctg_impact or {})
    out["teams"] = teams_out
    return out


__all__ = ["augment_ctg_impact_with_lineups"]
