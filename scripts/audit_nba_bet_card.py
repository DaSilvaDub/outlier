"""Grade yesterday's NBA Master Report Bet Card picks against final boxscores."""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def _default_yesterday_et(now: datetime | None = None) -> str:
    current = datetime.now(ET) if now is None else now.astimezone(ET)
    return (current.date() - timedelta(days=1)).isoformat()


def _find_latest_master_json(reports_dir: Path, day: str) -> Path | None:
    matches = sorted(
        reports_dir.rglob(f"nba_master_{day}_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return matches[0] if matches else None


def _load_final_scores(store_path: Path, day: str) -> dict[str, dict[str, Any]]:
    if not store_path.exists():
        return {}
    conn = sqlite3.connect(store_path)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT game_id, start_utc, home, away, home_pts, away_pts "
            "FROM games WHERE home_pts IS NOT NULL AND away_pts IS NOT NULL"
        )
        out: dict[str, dict[str, Any]] = {}
        for gid, start_utc, home, away, h_pts, a_pts in cur.fetchall():
            try:
                dt_et = datetime.fromisoformat(start_utc).astimezone(ET).date().isoformat()
            except ValueError:
                continue
            if dt_et == day:
                out[f"{away}@{home}"] = {
                    "game_id": gid,
                    "home": home,
                    "away": away,
                    "home_pts": int(h_pts),
                    "away_pts": int(a_pts),
                }
        return out
    finally:
        conn.close()


def _grade_pick(cand: dict[str, Any], score: dict[str, Any] | None) -> tuple[str, float]:
    if not score:
        return "PENDING", 0.0
    odds_raw = cand.get("odds")
    if not odds_raw:
        return "UNKNOWN", 0.0
    mkt = cand.get("market")
    side = cand.get("side")
    line = cand.get("line")
    odds = float(odds_raw)
    units = float(cand.get("units") or 0.0)
    dec = (1.0 + odds / 100.0) if odds > 0 else (1.0 + 100.0 / abs(odds))
    h_pts, a_pts = score["home_pts"], score["away_pts"]

    if mkt == "ML":
        won = (h_pts > a_pts) if side == "HOME" else (a_pts > h_pts)
        res = "WIN" if won else "LOSS"
    elif mkt == "SPREAD":
        diff = (h_pts - a_pts) + float(line or 0.0)
        if diff == 0:
            res = "PUSH"
        elif (diff > 0 and side == "HOME") or (diff < 0 and side == "AWAY"):
            res = "WIN"
        else:
            res = "LOSS"
    elif mkt in ("TOTAL", "HOME_TOTAL", "AWAY_TOTAL"):
        val = h_pts + a_pts if mkt == "TOTAL" else (h_pts if mkt == "HOME_TOTAL" else a_pts)
        target = float(line or 0.0)
        if val == target:
            res = "PUSH"
        elif (val > target and side == "OVER") or (val < target and side == "UNDER"):
            res = "WIN"
        else:
            res = "LOSS"
    else:
        return "UNKNOWN", 0.0

    pnl = units * (dec - 1.0) if res == "WIN" else (-units if res == "LOSS" else 0.0)
    return res, round(pnl, 3)


def run_audit(day: str, reports_dir: Path, store_path: Path, out_dir: Path) -> dict[str, Any]:
    master_path = _find_latest_master_json(reports_dir, day)
    if not master_path:
        return {"day": day, "status": "skipped", "reason": "no master json"}
    with open(master_path, "r", encoding="utf-8") as f:
        master = json.load(f)
    scores = _load_final_scores(store_path, day)
    picks = [c for c in master.get("candidates", []) if float(c.get("units") or 0.0) > 0.0]

    graded: list[dict[str, Any]] = []
    total_pnl = 0.0
    for c in picks:
        sc = scores.get(c.get("game", ""))
        outcome, pnl = _grade_pick(c, sc)
        total_pnl += pnl
        graded.append(
            {
                "game": c.get("game"),
                "market": c.get("market"),
                "side": c.get("side"),
                "line": c.get("line"),
                "odds": c.get("odds"),
                "units": c.get("units"),
                "final": f"{sc['away_pts']}-{sc['home_pts']}" if sc else "PENDING",
                "outcome": outcome,
                "pnl_u": pnl,
            }
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    md_lines = [
        f"# NBA Bet Card Postgame Audit — {day}",
        f"*Source: `{master_path.name}` · Picks graded: {len(graded)} · Net PnL: **{total_pnl:+.2f}u***",
        "",
        "| Game | Market | Side | Line | Odds | Units | Final (A-H) | Outcome | PnL |",
        "|---|---|---|---:|---:|---:|---|---|---:|",
    ]
    for g in graded:
        ln_str = f"{g['line']:g}" if g["line"] is not None else "—"
        odds = g.get("odds")
        odds_cell = f"{int(odds):+d}" if odds else "—"
        md_lines.append(
            f"| {g['game']} | {g['market']} | {g['side']} | {ln_str} | {odds_cell} | "
            f"{g['units']:.1f}u | {g['final']} | **{g['outcome']}** | {g['pnl_u']:+.2f}u |"
        )
    if not graded:
        md_lines.append("| — | — | — | — | — | — | — | NO PLAYS | 0.00u |")

    md_path = out_dir / f"NBA_Bet_Card_Audit_{day}.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return {"day": day, "status": "ok", "picks": len(graded), "pnl_u": round(total_pnl, 3), "report": str(md_path)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Grade NBA Master Report Bet Card picks.")
    parser.add_argument("--date", default=_default_yesterday_et())
    parser.add_argument("--reports-dir", type=Path, default=Path.home() / "outlier_nba_data" / "reports")
    parser.add_argument("--store", type=Path, default=Path.home() / "outlier_nba_data" / "store" / "nba_games.sqlite3")
    parser.add_argument("--out-dir", type=Path, default=Path.home() / "outlier_nba_data" / "reports")
    args = parser.parse_args()
    res = run_audit(args.date, args.reports_dir, args.store, args.out_dir)
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
