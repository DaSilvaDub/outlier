"""Audit daily NBA_Master_Report shadow leans against completed box scores."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from outlier_nba.identity import resolve_team

ET = ZoneInfo("America/New_York")
DEFAULT_REPORTS_DIR = Path(r"C:\Users\dasil\outlier_nba_data\reports")
DEFAULT_STORE = Path(r"C:\Users\dasil\outlier_nba_data\store\nba_games.sqlite3")
ESPN_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={ymd}&limit=100"


def _load_sibling(name: str):
    path = Path(__file__).with_name(name)
    spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_CARD = _load_sibling("audit_nba_bet_card.py")


def _default_slate_date() -> str:
    # The task runs 15:00-02:00 ET. After midnight the slate is still yesterday,
    # the same date the 06:00 bet-card audit picks.
    current = datetime.now(ET)
    if current.hour < 6:
        return _CARD._default_yesterday_et(current)
    return current.date().isoformat()


def _norm_team(abbr: str) -> str:
    return resolve_team(abbr) or abbr.upper()


def _fetch_espn_finals(day: str) -> tuple[dict[str, dict], dict[str, dict]]:
    by_id: dict[str, dict] = {}
    by_matchup: dict[str, dict] = {}
    try:
        url = ESPN_SCOREBOARD.format(ymd=day.replace("-", ""))
        with urlopen(url, timeout=15) as resp:
            board = json.load(resp)
        for ev in board.get("events", []):
            comp = (ev.get("competitions") or [{}])[0]
            state = ((comp.get("status") or {}).get("type") or {}).get("state")
            if state != "post":
                continue
            teams = {c.get("homeAway"): c for c in comp.get("competitors", [])}
            if "home" not in teams or "away" not in teams:
                continue
            home = _norm_team(teams["home"]["team"]["abbreviation"])
            away = _norm_team(teams["away"]["team"]["abbreviation"])
            rec = {
                "game_id": str(ev.get("id")),
                "home": home,
                "away": away,
                "home_pts": int(teams["home"]["score"]),
                "away_pts": int(teams["away"]["score"]),
            }
            by_id[rec["game_id"]] = rec
            by_matchup[f"{away}@{home}"] = rec
    except Exception:
        pass
    return by_id, by_matchup


def _latest_master_json(reports_dir: Path, day: str) -> Path | None:
    matches = sorted(reports_dir.glob(f"nba_master_{day}_*.json"))
    return matches[-1] if matches else None


def audit_day(day: str, reports_dir: Path, store: Path) -> dict:
    master_path = _latest_master_json(reports_dir, day)
    if master_path is None:
        return {"day": day, "status": "no_master_json", "bets": [], "games_final": 0}

    with open(master_path, "r", encoding="utf-8") as f:
        master = json.load(f)

    scores_by_id, scores_by_matchup = _fetch_espn_finals(day)
    for rec in _CARD._load_final_scores(store, day).values():
        scores_by_id.setdefault(str(rec["game_id"]), rec)
        scores_by_matchup.setdefault(f"{rec['away']}@{rec['home']}", rec)

    bets = [c for c in master.get("candidates", []) if float(c.get("units", 0.0)) > 0]
    graded = []
    total_pnl = 0.0
    total_staked_final = 0.0
    wins = losses = pushes = pending = 0

    for b in bets:
        sc = scores_by_id.get(str(b.get("event_id"))) or scores_by_matchup.get(b.get("game", ""))
        if sc is None:
            pending += 1
            graded.append({**b, "result": "PENDING", "pnl_units": 0.0, "final_score": None})
            continue
        res, pnl = _CARD._grade_pick(b, sc)
        graded.append({
            **b,
            "result": res,
            "pnl_units": pnl,
            "final_score": f"{sc['away']} {sc['away_pts']} - {sc['home']} {sc['home_pts']}",
        })
        if res not in ("WIN", "LOSS", "PUSH"):
            continue
        if res == "WIN":
            wins += 1
        elif res == "LOSS":
            losses += 1
        else:
            pushes += 1
        total_pnl += pnl
        total_staked_final += float(b["units"])

    # Also compare board projections vs finals
    board_rows = []
    for g in master.get("board", []):
        match = f"{g['away']}@{g['home']}"
        sc = scores_by_id.get(str(g.get("event_id"))) or scores_by_matchup.get(match)
        if sc:
            act_tot = sc["home_pts"] + sc["away_pts"]
            act_mgn = sc["home_pts"] - sc["away_pts"]
            board_rows.append({
                "game": match,
                "proj": f"{g['away_pts']:.1f}-{g['home_pts']:.1f} (tot {g['total_mean']:.1f})",
                "actual": f"{sc['away_pts']}-{sc['home_pts']} (tot {act_tot})",
                "tot_err": round(g["total_mean"] - act_tot, 1),
                "mgn_err": round(g["margin_mean"] - act_mgn, 1),
            })

    summary = {
        "day": day,
        "status": "ok",
        "source_master": str(master_path),
        "updated_et": datetime.now(ET).strftime("%Y-%m-%d %H:%M ET"),
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "pending": pending,
        "staked_final_u": round(total_staked_final, 2),
        "pnl_u": round(total_pnl, 4),
        "bets": graded,
        "board_comparison": board_rows,
    }

    out_json = reports_dir / f"NBA_Postgame_Audit_{day}.json"
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    lines = [
        f"# NBA Postgame Audit — {day}",
        f"*Updated {summary['updated_et']} · Source `{master_path.name}`*",
        "",
        f"**Record:** {wins}-{losses}-{pushes} ({pending} pending) | **Staked (final):** {total_staked_final:.1f}u | **P&L:** {total_pnl:+.2f}u",
        "",
        "## Bet Card Grading",
        "",
        "| Game | Market | Side / Line | Odds | Units | Final Score | Result | P&L |",
        "|---|---|---|---|---:|---|---|---:|",
    ]
    for g in graded:
        sel = f"{g.get('team', '')} {g.get('side')} {g.get('line') or ''}".strip()
        odds = g.get("odds")
        odds_cell = f"{int(odds):+d}" if odds else "—"
        lines.append(
            f"| {g['game']} | {g['market']} | {sel} | {odds_cell} | {g['units']:.1f}u | "
            f"{g['final_score'] or 'PENDING'} | **{g['result']}** | {g['pnl_units']:+.2f}u |"
        )
    if board_rows:
        lines += [
            "",
            "## Projection vs Final",
            "",
            "| Game | Model Proj | Actual Final | Total Err | Margin Err |",
            "|---|---|---|---:|---:|",
        ]
        for r in board_rows:
            lines.append(f"| {r['game']} | {r['proj']} | {r['actual']} | {r['tot_err']:+.1f} | {r['mgn_err']:+.1f} |")

    out_md = reports_dir / f"NBA_Postgame_Audit_{day}.md"
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit NBA master report bets against settled games.")
    ap.add_argument("--date", default=_default_slate_date())
    ap.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS_DIR)
    ap.add_argument("--store", type=Path, default=DEFAULT_STORE)
    args = ap.parse_args()
    res = audit_day(args.date, args.reports_dir, args.store)
    print(json.dumps({k: v for k, v in res.items() if k not in ("bets", "board_comparison")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
