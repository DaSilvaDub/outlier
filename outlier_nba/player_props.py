"""Price Outlier two-way player-prop quotes against ``player_model`` projections."""

from __future__ import annotations

import math
from typing import Any

from outlier_nba.identity import name_key

OUTLIER_MARKET_MAP = {
    "POINTS": "PTS",
    "REBOUNDS": "REB",
    "ASSISTS": "AST",
    "THREE_POINTERS": "3PM",
    "POINTS_REBOUNDS_ASSISTS": "PRA",
}

MIN_EV = 0.05
MIN_EDGE_PP = 0.02
MIN_ODDS = -250
MAX_ODDS = 150
MIN_GAMES = 5
MIN_MINUTES = 15.0


def _american_to_implied(odds: int | float) -> float:
    if odds < 0:
        return abs(odds) / (abs(odds) + 100.0)
    return 100.0 / (odds + 100.0)


def _american_to_profit(odds: int | float) -> float:
    if odds < 0:
        return 100.0 / abs(odds)
    return odds / 100.0


def _poisson_pmf(k: int, mu: float) -> float:
    if k < 0 or mu <= 0:
        return 1.0 if k == 0 and mu <= 0 else 0.0
    return math.exp(k * math.log(mu) - mu - math.lgamma(k + 1))


def _nb_pmf(k: int, mu: float, var: float) -> float:
    if k < 0:
        return 0.0
    if mu <= 0:
        return 1.0 if k == 0 else 0.0
    if var <= mu * 1.001:
        return _poisson_pmf(k, mu)
    r = (mu * mu) / (var - mu)
    p = r / (r + mu)
    log_pmf = (
        math.lgamma(k + r)
        - math.lgamma(k + 1)
        - math.lgamma(r)
        + r * math.log(p)
        + k * math.log(1.0 - p)
    )
    return math.exp(log_pmf)


def outcome_probabilities(line: float, mu: float, var: float) -> tuple[float, float, float]:
    """Return ``(p_over, p_under, p_push)`` for a discrete count stat."""
    if mu <= 0:
        if line < 0:
            return 1.0, 0.0, 0.0
        if line == 0:
            return 0.0, 0.0, 1.0
        return 0.0, 1.0, 0.0
    is_int = abs(line - round(line)) < 1e-6
    k_int = int(round(line)) if is_int else math.floor(line)
    # Sum PMF up to floor(line); guard against extreme tails with normal fallback.
    if k_int > 200:
        sd = math.sqrt(max(var, 1e-6))
        z_under = (line - 0.5 - mu) / sd if is_int else (line - mu) / sd
        z_over = (line + 0.5 - mu) / sd if is_int else (line - mu) / sd
        p_under = 0.5 * (1.0 + math.erf(z_under / math.sqrt(2.0)))
        p_over = 1.0 - 0.5 * (1.0 + math.erf(z_over / math.sqrt(2.0)))
        p_push = max(0.0, 1.0 - p_over - p_under)
        return p_over, p_under, p_push

    cdf_le = 0.0
    p_eq = 0.0
    for k in range(0, k_int + 1):
        pk = _nb_pmf(k, mu, var)
        cdf_le += pk
        if is_int and k == k_int:
            p_eq = pk
    cdf_le = min(1.0, max(0.0, cdf_le))
    p_push = min(1.0, max(0.0, p_eq)) if is_int else 0.0
    p_under = max(0.0, cdf_le - p_push)
    p_over = max(0.0, 1.0 - cdf_le)
    return p_over, p_under, p_push


def _player_stat(row: dict[str, Any], stat_key: str) -> tuple[float, float] | None:
    stats = row.get("stats") or {}
    if stat_key in stats:
        entry = stats[stat_key]
        return float(entry["mean"]), float(entry["variance"])
    if stat_key == "PRA" and all(k in stats for k in ("PTS", "REB", "AST")):
        mu = sum(float(stats[k]["mean"]) for k in ("PTS", "REB", "AST"))
        var = sum(float(stats[k]["variance"]) for k in ("PTS", "REB", "AST"))
        return mu, var
    return None


def price_outlier_props(
    player_report: dict[str, Any] | None,
    market_receipt: dict[str, Any] | None,
) -> dict[str, Any]:
    """Price captured Outlier two-way player props against ``player_report``."""
    if not player_report or not market_receipt:
        return {"total_pairs": 0, "matched_pairs": 0, "rows": [], "qualified": []}

    by_event_player: dict[tuple[str, str], dict[str, Any]] = {}
    for row in player_report.get("rows") or []:
        eid = str(row.get("event_id") or "")
        key = name_key(row.get("player") or "")
        if eid and key:
            by_event_player[(eid, key)] = row

    games = market_receipt.get("games") or {}
    total_pairs = 0
    matched_pairs = 0
    best_by_prop: dict[tuple[str, str, str, float], dict[str, Any]] = {}

    for event_id, gdata in games.items():
        if not isinstance(gdata, dict):
            continue
        pp = gdata.get("PLAYER_PROP") or {}
        pairs = pp.get("price_pairs") or []
        if not isinstance(pairs, list):
            continue
        for pair in pairs:
            total_pairs += 1
            stat_key = OUTLIER_MARKET_MAP.get(str(pair.get("market") or "").upper())
            if not stat_key:
                continue
            p_row = by_event_player.get((str(event_id), name_key(pair.get("player") or "")))
            if not p_row:
                continue
            moments = _player_stat(p_row, stat_key)
            if not moments:
                continue
            mu, var = moments
            try:
                line = float(pair["line"])
                over_odds = int(pair["sides"]["OVER"]["odds"])
                under_odds = int(pair["sides"]["UNDER"]["odds"])
            except (KeyError, TypeError, ValueError):
                continue

            matched_pairs += 1
            p_over, p_under, p_push = outcome_probabilities(line, mu, var)
            imp_over = _american_to_implied(over_odds)
            imp_under = _american_to_implied(under_odds)
            overround = imp_over + imp_under
            if overround <= 0:
                continue
            mkt_p_over = (imp_over / overround) * (1.0 - p_push)
            mkt_p_under = (imp_under / overround) * (1.0 - p_push)

            ev_over = p_over * _american_to_profit(over_odds) - p_under
            ev_under = p_under * _american_to_profit(under_odds) - p_over

            for side, odds, model_p, mkt_p, be_p, ev in (
                ("OVER", over_odds, p_over, mkt_p_over, imp_over * (1.0 - p_push), ev_over),
                ("UNDER", under_odds, p_under, mkt_p_under, imp_under * (1.0 - p_push), ev_under),
            ):
                edge_pp = model_p - be_p
                b = _american_to_profit(odds)
                full_kelly = max(0.0, ev / b) if b > 0 else 0.0
                qtr_kelly = round(min(0.50, math.floor(0.25 * full_kelly * 100.0 * 4.0) / 4.0), 2)
                gates: list[str] = []
                if not (MIN_ODDS <= odds <= MAX_ODDS):
                    gates.append("F4_ODDS")
                if ev < MIN_EV:
                    gates.append("EV_LT_5PCT")
                if edge_pp < MIN_EDGE_PP:
                    gates.append("EDGE_LT_2PP")
                if int(p_row.get("games") or 0) < MIN_GAMES:
                    gates.append("MIN_GAMES")
                if float(p_row.get("minutes") or 0.0) < MIN_MINUTES:
                    gates.append("MIN_MINUTES")
                statuses = {s.lower() for s in (p_row.get("status") or [])}
                if statuses & {"out", "doubtful", "inactive", "suspended", "out for season"}:
                    gates.append("INJURY_STATUS")

                dedup_key = (str(event_id), p_row["player"], stat_key, line)
                candidate = {
                    "event_id": str(event_id),
                    "team": p_row["team"],
                    "player": p_row["player"],
                    "market": stat_key,
                    "line": line,
                    "side": side,
                    "book": str(pair.get("book") or ""),
                    "odds": odds,
                    "proj_mean": round(mu, 2),
                    "proj_var": round(var, 2),
                    "model_p": round(model_p, 4),
                    "mkt_p": round(mkt_p, 4),
                    "push_p": round(p_push, 4),
                    "be_p": round(be_p, 4),
                    "edge_pp": round(edge_pp, 4),
                    "ev": round(ev, 4),
                    "qtr_kelly": qtr_kelly,
                    "method": p_row.get("method", "logs"),
                    "ctg_views": f"{len(p_row.get('player_views') or [])}/15",
                    "status": ", ".join(p_row.get("status") or []) or "Unlisted",
                    "gates": gates,
                    "qualified": len(gates) == 0,
                }
                prev = best_by_prop.get(dedup_key)
                if prev is None or candidate["ev"] > prev["ev"]:
                    best_by_prop[dedup_key] = candidate

    rows = sorted(best_by_prop.values(), key=lambda r: r["ev"], reverse=True)
    qualified = [r for r in rows if r["qualified"]]
    return {
        "total_pairs": total_pairs,
        "matched_pairs": matched_pairs,
        "rows": rows,
        "qualified": qualified,
    }


def render_prop_board(prop_board: dict[str, Any] | None, *, limit: int = 25) -> list[str]:
    """Render a markdown summary table of priced Outlier player props."""
    if not prop_board or not prop_board.get("rows"):
        return []
    rows = prop_board["rows"]
    qualified = prop_board.get("qualified") or []
    lines = [
        "## Player Prop Value Board (Outlier Live Quotes)",
        "",
        f"Evaluated **{prop_board['matched_pairs']}** matched two-way Outlier prop quotes "
        f"({prop_board['total_pairs']} captured) against `player_model` "
        f"(Negative Binomial / Poisson, push-aware). "
        f"**{len(qualified)}** passed research hurdles (EV ≥ +5.0%, edge ≥ +2.0 pp, `-250 <= odds <= +150`).",
        "",
        "| Rank | Team | Player | Market | Side / Line | Book | Odds | Proj | Model P | Mkt P | EV ROI | Method / CTG | Gate Status |",
        "|---:|---|---|---|---|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for idx, r in enumerate(rows[:limit], start=1):
        status = "RESEARCH PASS" if r["qualified"] else ", ".join(r["gates"])
        lines.append(
            f"| {idx} | {r['team']} | {r['player']} | {r['market']} | "
            f"{r['side']} {r['line']} | {r['book']} | {r['odds']:+d} | "
            f"{r['proj_mean']:.2f} | {r['model_p']:.1%} | {r['mkt_p']:.1%} | "
            f"{r['ev']:+.1%} | {r['method']} ({r['ctg_views']}) | {status} |"
        )
    lines.append("")
    return lines
