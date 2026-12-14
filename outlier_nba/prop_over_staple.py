"""Top player prop OVER staple for NBA Master Reports.

Combines live Outlier player-prop quotes from the slate market receipt with
recent player box-score hit rates (L5 / L10 / Season), current injury
exclusions, starting-lineup positions, and Hashtag Defense-vs-Position data.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from outlier_nba import data_dirs

STAPLE_MARKETS: tuple[tuple[str, str], ...] = (
    ("POINTS_REBOUNDS_ASSISTS", "PRA"),
    ("POINTS", "PTS"),
    ("REBOUNDS", "REB"),
    ("ASSISTS", "AST"),
)

_DEFAULT_NBA_ACTIVE = Path(r"G:\My Drive\Sports_Analytics\01_Active\NBA_Active")
_TEAM_ALIASES = {"SA": "SAS", "NO": "NOP", "GS": "GSW", "NY": "NYK", "UTAH": "UTA", "WSH": "WAS"}
_BLOCKED_INJURY_STATUSES = frozenset({"out", "doubtful", "questionable"})


def _norm_team(team: str) -> str:
    return _TEAM_ALIASES.get(team.strip().upper(), team.strip().upper())


def _load_lineup_positions(day: str, lineups_path: Path | None) -> dict[str, tuple[str, str, bool]]:
    """Return ``{player_lower: (team, pos, is_starter)}`` if lineup JSON is available."""
    candidates: list[Path] = []
    if lineups_path is not None:
        candidates.append(lineups_path)
    else:
        lu_dir = _DEFAULT_NBA_ACTIVE / "MATCHUP" / "Starting LineUp"
        candidates.extend([lu_dir / f"nba_lineups_{day}.json", lu_dir / "nba_lineups.json"])
    for path in candidates:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        out: dict[str, tuple[str, str, bool]] = {}
        for g in data.get("games", []):
            for team, pos_map in (g.get("lineups") or {}).items():
                t_norm = _norm_team(team)
                for pos, info in (pos_map or {}).items():
                    pname = (info.get("standardized_player_name") or info.get("player") or "").strip()
                    if pname:
                        out[pname.lower()] = (t_norm, pos, True)
        return out
    return {}


def _load_dvp_map(dvp_path: Path | None) -> dict[tuple[str, str], dict[str, Any]]:
    """Return ``{(pos, opp_team): row}`` from Hashtag DvP JSON if available."""
    path = dvp_path
    if path is None:
        dvp_dir = _DEFAULT_NBA_ACTIVE / "MATCHUP" / "hashtag"
        if dvp_dir.exists():
            matches = sorted(dvp_dir.glob("nba_defense_vs_position_*.json"))
            if matches:
                path = matches[-1]
    if path is None or not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8")).get("defenseVsPosition", {})
    except Exception:
        return {}
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for pos, rows in raw.items():
        for row in rows:
            team = _norm_team(str(row.get("team", "")))
            if team:
                out[(pos, team)] = row
    return out


def _load_player_logs(db_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Load played box-score rows ordered newest-first per player name."""
    if not db_path.exists():
        return {}
    logs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT name, team, position, start_utc, minutes, pts, reb, ast "
            "FROM player_games WHERE played=1 AND minutes > 0 ORDER BY start_utc DESC"
        )
        for row in rows:
            logs[str(row["name"]).strip().lower()].append(dict(row))
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    return logs


def _stat_val(row: dict[str, Any], market: str) -> float:
    pts = float(row.get("pts") or 0)
    reb = float(row.get("reb") or 0)
    ast = float(row.get("ast") or 0)
    if market == "POINTS":
        return pts
    if market == "REBOUNDS":
        return reb
    if market == "ASSISTS":
        return ast
    if market == "POINTS_REBOUNDS_ASSISTS":
        return pts + reb + ast
    return 0.0


def _dvp_context(
    dvp_map: dict[tuple[str, str], dict[str, Any]],
    pos: str,
    opp: str,
    market: str,
    short_label: str,
) -> tuple[str, float]:
    """Return ``(summary_text, normalized_score)`` for opponent DvP."""
    entry = dvp_map.get((pos, opp))
    if not entry:
        return "", 0.0
    pa = entry.get("propAnalysis", {})
    if market == "POINTS_REBOUNDS_ASSISTS":
        rks = [int(pa.get(s, {}).get("defRank", 15)) for s in ("PTS", "REB", "AST")]
        avg_rk = statistics.mean(rks)
        return f"DvP({pos} vs {opp}): PTS#{rks[0]}/REB#{rks[1]}/AST#{rks[2]}", (avg_rk - 15.0) / 15.0
    info = pa.get(short_label, {})
    rk = int(info.get("defRank", 15))
    grade = info.get("grade", "")
    edge = info.get("propEdge", "")
    return f"DvP({pos} vs {opp}): #{rk} {grade} ({edge})".strip(), (rk - 15.0) / 15.0


def build_top_prop_overs(
    price_audit: dict[str, Any],
    result: Any,
    *,
    player_boxes_db: Path | None = None,
    lineups_path: Path | None = None,
    dvp_path: Path | None = None,
    top_n: int = 2,
) -> tuple[dict[str, Any], ...]:
    """Rank the strongest OVER player props per market (PRA, PTS, REB, AST).

    Returns a tuple of dicts ready for JSON serialization and Markdown rendering.
    """
    games_audit = (price_audit or {}).get("games") or {}
    if not games_audit:
        return ()

    db_path = player_boxes_db or (data_dirs.data_dir() / "store" / "nba_player_boxes.sqlite3")
    p_logs = _load_player_logs(db_path)
    if not p_logs:
        return ()

    eid_game: dict[str, tuple[str, str]] = {}
    team_opp: dict[str, str] = {}
    blocked_players: set[str] = set()
    for g in result.projections:
        eid_game[g.event_id] = (g.away, g.home)
        team_opp[g.away] = g.home
        team_opp[g.home] = g.away
        for inj in (*g.injuries_away, *g.injuries_home):
            if str(inj.status).strip().lower() in _BLOCKED_INJURY_STATUSES:
                blocked_players.add(inj.player.strip().lower())

    lineup_pos = _load_lineup_positions(result.day, lineups_path)
    dvp_map = _load_dvp_map(dvp_path)

    raw_props: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    wanted = {m for m, _ in STAPLE_MARKETS}
    for eid, g_audit in games_audit.items():
        away, home = eid_game.get(eid, ("?", "?"))
        for pp in (g_audit.get("PLAYER_PROP") or {}).get("price_pairs") or []:
            mkt = pp.get("market")
            if mkt not in wanted:
                continue
            over = (pp.get("sides") or {}).get("OVER") or {}
            odds = over.get("odds")
            line = pp.get("line")
            if odds is None or line is None:
                continue
            raw_props[(str(pp["player"]).strip(), mkt, away, home)].append(
                {"book": str(pp.get("book") or ""), "line": float(line), "over_odds": int(odds)}
            )

    ranked_all: list[dict[str, Any]] = []
    for mkt, short in STAPLE_MARKETS:
        cands: list[dict[str, Any]] = []
        for (player, m, away, home), quotes in raw_props.items():
            if m != mkt:
                continue
            pl = player.lower()
            if pl in blocked_players:
                continue
            by_line: dict[float, list[dict[str, Any]]] = defaultdict(list)
            for q in quotes:
                if -155 <= q["over_odds"] <= 150:
                    by_line[q["line"]].append(q)
            if not by_line:
                continue
            best_line = max(
                by_line.keys(),
                key=lambda ln: (
                    len(by_line[ln]),
                    -abs(statistics.mean(q["over_odds"] for q in by_line[ln]) + 110),
                ),
            )
            line_quotes = by_line[best_line]
            best_q = max(line_quotes, key=lambda q: q["over_odds"])

            logs = p_logs.get(pl, [])
            if len(logs) < 5:
                continue
            l5_min = statistics.mean(float(r.get("minutes") or 0) for r in logs[:5])
            if l5_min < 18.0:
                continue
            vals = [_stat_val(r, mkt) for r in logs]
            l5, l10 = vals[:5], vals[:10]
            l5_hit = sum(1 for v in l5 if v > best_line) / len(l5)
            l10_hit = sum(1 for v in l10 if v > best_line) / len(l10)
            szn_hit = sum(1 for v in vals if v > best_line) / len(vals)
            l5_avg = statistics.mean(l5)
            l10_avg = statistics.mean(l10)
            szn_avg = statistics.mean(vals)

            team = str(logs[0].get("team") or "")
            pos_info = lineup_pos.get(pl)
            pos = pos_info[1] if pos_info else str(logs[0].get("position") or "")
            opp = team_opp.get(team, "?")
            dvp_str, dvp_score = _dvp_context(dvp_map, pos, opp, mkt, short)

            cushion = (l10_avg - best_line) / max(best_line, 1.0)
            starter_bonus = 0.08 if pos_info else 0.0
            score = (
                0.35 * l10_hit
                + 0.30 * l5_hit
                + 0.15 * szn_hit
                + 0.15 * min(max(cushion, -0.5), 0.5)
                + 0.05 * dvp_score
                + starter_bonus
            )
            cands.append(
                {
                    "market": short,
                    "player": player,
                    "team": team,
                    "opp": opp,
                    "matchup": f"{away}@{home}",
                    "pos": pos,
                    "starter": bool(pos_info),
                    "line": best_line,
                    "odds": best_q["over_odds"],
                    "book": best_q["book"],
                    "n_books": len(line_quotes),
                    "l5_hit": round(l5_hit, 4),
                    "l5_avg": round(l5_avg, 1),
                    "l10_hit": round(l10_hit, 4),
                    "l10_avg": round(l10_avg, 1),
                    "szn_hit": round(szn_hit, 4),
                    "szn_avg": round(szn_avg, 1),
                    "n_games": len(vals),
                    "dvp": dvp_str,
                    "score": round(score, 4),
                }
            )
        cands.sort(key=lambda c: c["score"], reverse=True)
        ranked_all.extend(cands[:top_n])

    return tuple(ranked_all)


__all__ = ["STAPLE_MARKETS", "build_top_prop_overs"]
