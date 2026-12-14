"""Matchup game scripts and top performers for NBA Master Reports."""

from __future__ import annotations

import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from outlier_nba import data_dirs
from outlier_nba.prop_over_staple import _load_lineup_positions, _load_player_logs


def _script_archetype(margin_home: float, total_mean: float, poss: float) -> str:
    abs_m = abs(margin_home)
    if abs_m <= 4.5:
        return "Competitive Shootout" if total_mean >= 225.0 or poss >= 100.5 else "Tight Half-Court Battle"
    if abs_m <= 9.5:
        return "High-Scoring Favorite Control" if total_mean >= 225.0 else "Controlled Favorite Edge"
    return "Blowout / Garbage-Time Risk"


def _top_performers_for_team(
    team: str,
    p_logs: dict[str, list[dict[str, Any]]],
    lineup_pos: dict[str, tuple[str, str, bool]],
    out_players: set[str],
    player_report_rows: list[dict[str, Any]],
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Return top performers for ``team`` sorted by recent L5 PRA (or model projection)."""
    # Index player_report projections if available
    proj_by_name: dict[str, dict[str, Any]] = {}
    for r in player_report_rows:
        if str(r.get("team", "")).upper() == team.upper():
            proj_by_name[str(r.get("player", "")).strip().lower()] = r

    team_players: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pl, logs in p_logs.items():
        if not logs or str(logs[0].get("team", "")).upper() != team.upper():
            continue
        if pl in out_players:
            continue
        seen.add(pl)
        l5 = logs[:5]
        pts_l5 = statistics.mean(float(r.get("pts") or 0) for r in l5)
        reb_l5 = statistics.mean(float(r.get("reb") or 0) for r in l5)
        ast_l5 = statistics.mean(float(r.get("ast") or 0) for r in l5)
        min_l5 = statistics.mean(float(r.get("minutes") or 0) for r in l5)
        pra_l5 = pts_l5 + reb_l5 + ast_l5
        pos_info = lineup_pos.get(pl)
        proj = proj_by_name.get(pl)
        proj_pts = (proj or {}).get("stats", {}).get("PTS", {}).get("mean")
        team_players.append(
            {
                "player": str(logs[0].get("name") or pl.title()),
                "team": team,
                "pos": pos_info[1] if pos_info else str(logs[0].get("position") or ""),
                "starter": bool(pos_info),
                "min_l5": round(min_l5, 1),
                "pts_l5": round(pts_l5, 1),
                "reb_l5": round(reb_l5, 1),
                "ast_l5": round(ast_l5, 1),
                "pra_l5": round(pra_l5, 1),
                "proj_pts": round(float(proj_pts), 1) if proj_pts is not None else None,
            }
        )

    # Fallback to player_report_rows if box-score store had no rows for this team
    if not team_players and player_report_rows:
        for r in player_report_rows:
            if str(r.get("team", "")).upper() != team.upper():
                continue
            pname = str(r.get("player", "")).strip()
            pl = pname.lower()
            if pl in out_players or pl in seen:
                continue
            stats = r.get("stats") or {}
            pts = float((stats.get("PTS") or {}).get("mean") or 0)
            reb = float((stats.get("REB") or {}).get("mean") or 0)
            ast = float((stats.get("AST") or {}).get("mean") or 0)
            pos_info = lineup_pos.get(pl)
            team_players.append(
                {
                    "player": pname,
                    "team": team,
                    "pos": pos_info[1] if pos_info else "",
                    "starter": bool(pos_info),
                    "min_l5": round(float(r.get("minutes") or 0), 1),
                    "pts_l5": round(pts, 1),
                    "reb_l5": round(reb, 1),
                    "ast_l5": round(ast, 1),
                    "pra_l5": round(pts + reb + ast, 1),
                    "proj_pts": round(pts, 1),
                }
            )

    team_players.sort(key=lambda x: (x["pra_l5"], x["pts_l5"]), reverse=True)
    return team_players[:limit]


def build_game_scripts(
    result: Any,
    *,
    player_boxes_db: Path | None = None,
    lineups_path: Path | None = None,
    top_n: int = 3,
) -> tuple[dict[str, Any], ...]:
    """Build per-matchup game scripts and top performers for every game on the slate."""
    db_path = player_boxes_db or (data_dirs.data_dir() / "store" / "nba_player_boxes.sqlite3")
    p_logs = _load_player_logs(db_path)
    lineup_pos = _load_lineup_positions(result.day, lineups_path)
    player_rows = list((result.player_report or {}).get("rows") or [])

    scripts: list[dict[str, Any]] = []
    for g in result.projections:
        out_players: set[str] = set()
        inj_notes: list[str] = []
        for side_lbl, injs in ((g.away, g.injuries_away), (g.home, g.injuries_home)):
            if injs:
                inj_notes.append(
                    f"{side_lbl}: " + ", ".join(f"{n.player} ({n.status})" for n in injs)
                )
            for n in injs:
                if str(n.status).strip().lower() in ("out", "doubtful"):
                    out_players.add(n.player.strip().lower())

        fav = g.home if g.margin_mean >= 0 else g.away
        fav_margin = abs(g.margin_mean)
        archetype = _script_archetype(g.margin_mean, g.total_mean, g.poss)
        book_note = (
            f"Book {g.lines.book}: {g.home} {g.lines.sp_home_line:+g}, O/U {g.lines.tot_line:g}"
            if g.lines
            else "No book line"
        )
        caution_parts: list[str] = []
        spr_gap = abs(g.margin_mean + g.lines.sp_home_line) if g.lines else 0.0
        for side_lbl, injs in ((g.away, g.injuries_away), (g.home, g.injuries_home)):
            n_out = sum(1 for n in injs if str(n.status).strip().lower() in ("out", "doubtful"))
            if n_out >= 1 and spr_gap >= 3.5:
                caution_parts.append(
                    f"{side_lbl} ({n_out} Out/Doubtful, {spr_gap:.1f}-pt model-market gap)"
                )
        caution_note = (
            " Spread Caution: avoid pairing " + ", ".join(caution_parts) + " spread in player-prop SGPs."
            if caution_parts
            else ""
        )
        narrative = (
            f"{archetype} — model projects {g.away} {g.away_pts:.1f} – {g.home} {g.home_pts:.1f} "
            f"({fav} by {fav_margin:.1f}, total {g.total_mean:.1f}, pace {g.poss:.1f} poss). "
            f"{book_note}.{caution_note}"
        )

        away_top = _top_performers_for_team(g.away, p_logs, lineup_pos, out_players, player_rows, limit=top_n)
        home_top = _top_performers_for_team(g.home, p_logs, lineup_pos, out_players, player_rows, limit=top_n)

        scripts.append(
            {
                "event_id": g.event_id,
                "game": f"{g.away}@{g.home}",
                "away": g.away,
                "home": g.home,
                "archetype": archetype,
                "narrative": narrative,
                "injuries": "; ".join(inj_notes) or "none listed",
                "away_top_performers": away_top,
                "home_top_performers": home_top,
            }
        )
    return tuple(scripts)


__all__ = ["build_game_scripts"]
