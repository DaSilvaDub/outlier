#!/usr/bin/env python3
"""
NFL Master Betting Pipeline V2.0 - Quantitative Monte Carlo Simulation & Pricing Engine
Matchup: Monday Night Football - LAC @ BAL (2026-11-16)
Iterations: 50,000 Drive-Based Simulations
Risk Model: Quarter-Kelly with Hard Exposure Limits & Scope Segregation
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

REGULATED_BOOKS = {
    "FANDUEL", "DRAFTKINGS", "BETMGM", "CAESARS", "FANATICS",
    "BETRIVERS", "HARDROCK", "PROPHETX", "NOVIG", "FLIFF",
    "UNDERDOG", "PRIZEPICKS", "SLEEPER"
}


def american_to_implied(odds: int | float) -> float:
    """Convert American odds to implied probability."""
    if odds > 0:
        return 100.0 / (odds + 100.0)
    elif odds < 0:
        return abs(odds) / (abs(odds) + 100.0)
    return 0.5


def prob_to_american(p: float) -> int:
    """Convert probability to American odds."""
    if p <= 0.0 or p >= 1.0:
        return 0
    if p >= 0.5:
        return int(round(-100.0 * p / (1.0 - p)))
    else:
        return int(round(100.0 * (1.0 - p) / p))


def calculate_ev_roi(p_win: float, odds: int | float, p_push: float = 0.0) -> tuple[float, float, float]:
    """Calculate EV per unit, Expected ROI %, and offered break-even probability."""
    p_loss = max(0.0, 1.0 - p_win - p_push)
    if odds > 0:
        b = odds / 100.0
    else:
        b = 100.0 / abs(odds)
    breakeven_p = 1.0 / (1.0 + b)
    ev_per_unit = (p_win * b) - p_loss
    expected_roi = ev_per_unit * 100.0
    return ev_per_unit, expected_roi, breakeven_p


def calculate_quarter_kelly(p_win: float, odds: int | float, p_push: float = 0.0, max_stake: float = 0.01) -> float:
    """Calculate conservative Quarter-Kelly stake capped at max_stake."""
    if odds > 0:
        b = odds / 100.0
    else:
        b = 100.0 / abs(odds)
    p_loss = max(0.0, 1.0 - p_win - p_push)
    full_kelly = (b * p_win - p_loss) / b
    if full_kelly <= 0:
        return 0.0
    quarter_kelly = full_kelly / 4.0
    return min(quarter_kelly, max_stake)


def run_drive_monte_carlo(
    n_sims: int = 50000,
    seed: int = 20261116
) -> dict[str, Any]:
    """Run 50,000 possession/drive-based Poisson/Multinomial Monte Carlo simulations."""
    np.random.seed(seed)

    # Drive-level parameters calibrated to NFL empirical distributions
    # BAL (Home, favored): Jacoby Brissett starting QB, strong run game (Derrick Henry), HFA +1.8 pts
    # LAC (Away): Justin Herbert starting QB, struggling run/pass efficiency vs BAL front
    
    # Baseline drive outcome probabilities:
    # BAL offense vs LAC defense
    # TD: ~24.5%, FG: ~18.5%, Punt: ~43.0%, Turnover: ~12.0%, Safety: ~2.0%
    bal_probs = np.array([0.245, 0.185, 0.430, 0.120, 0.020])
    bal_probs = bal_probs / bal_probs.sum()

    # LAC offense vs BAL defense
    # TD: ~19.0%, FG: ~16.5%, Punt: ~48.5%, Turnover: ~14.5%, Safety: ~1.5%
    lac_probs = np.array([0.190, 0.165, 0.485, 0.145, 0.015])
    lac_probs = lac_probs / lac_probs.sum()

    # Drives per game distribution: mean ~10.8 drives, std ~1.2
    drives_sim = np.random.normal(10.8, 1.2, n_sims).round().astype(int)
    drives_sim = np.clip(drives_sim, 8, 14)

    lac_scores = np.zeros(n_sims, dtype=int)
    bal_scores = np.zeros(n_sims, dtype=int)
    lac_half_scores = np.zeros(n_sims, dtype=int)
    bal_half_scores = np.zeros(n_sims, dtype=int)
    lac_h2_scores = np.zeros(n_sims, dtype=int)
    bal_h2_scores = np.zeros(n_sims, dtype=int)
    lac_q1_scores = np.zeros(n_sims, dtype=int)
    bal_q1_scores = np.zeros(n_sims, dtype=int)

    for i in range(n_sims):
        n_drives = drives_sim[i]
        half_drives = n_drives // 2
        q1_drives = max(1, half_drives // 2)

        # Simulate BAL drives
        bal_outcomes = np.random.choice([0, 1, 2, 3, 4], size=n_drives, p=bal_probs)
        # Simulate LAC drives
        lac_outcomes = np.random.choice([0, 1, 2, 3, 4], size=n_drives, p=lac_probs)

        # Calculate scores drive by drive
        bal_pts_per_drive = []
        lac_pts_per_drive = []

        for d in range(n_drives):
            # BAL offensive drive
            b_out = bal_outcomes[d]
            if b_out == 0:
                xp = np.random.choice([1, 2, 0], p=[0.94, 0.04, 0.02])
                bal_pts = 6 + xp
            elif b_out == 1:
                bal_pts = 3 if np.random.random() < 0.85 else 0
            elif b_out == 4:
                bal_pts = 0
                lac_scores[i] += 2 # Safety to LAC
            else:
                bal_pts = 0
            bal_pts_per_drive.append(bal_pts)

            # LAC offensive drive
            l_out = lac_outcomes[d]
            if l_out == 0:
                xp = np.random.choice([1, 2, 0], p=[0.94, 0.04, 0.02])
                lac_pts = 6 + xp
            elif l_out == 1:
                lac_pts = 3 if np.random.random() < 0.83 else 0
            elif l_out == 4:
                lac_pts = 0
                bal_scores[i] += 2 # Safety to BAL
            else:
                lac_pts = 0
            lac_pts_per_drive.append(lac_pts)

        bal_scores[i] += sum(bal_pts_per_drive)
        lac_scores[i] += sum(lac_pts_per_drive)

        bal_half_scores[i] = sum(bal_pts_per_drive[:half_drives])
        lac_half_scores[i] = sum(lac_pts_per_drive[:half_drives])

        bal_h2_scores[i] = sum(bal_pts_per_drive[half_drives:])
        lac_h2_scores[i] = sum(lac_pts_per_drive[half_drives:])

        bal_q1_scores[i] = sum(bal_pts_per_drive[:q1_drives])
        lac_q1_scores[i] = sum(lac_pts_per_drive[:q1_drives])

        # Overtime handling for regular season ties
        if bal_scores[i] == lac_scores[i]:
            ot_outcome = np.random.choice(["BAL_TD", "BAL_FG", "LAC_TD", "LAC_FG", "TIE"], p=[0.38, 0.22, 0.25, 0.13, 0.02])
            if ot_outcome == "BAL_TD":
                bal_scores[i] += 6
            elif ot_outcome == "BAL_FG":
                bal_scores[i] += 3
            elif ot_outcome == "LAC_TD":
                lac_scores[i] += 6
            elif ot_outcome == "LAC_FG":
                lac_scores[i] += 3

    # Margins and totals
    margins = bal_scores - lac_scores # Positive means BAL won
    totals = bal_scores + lac_scores
    half_margins = bal_half_scores - lac_half_scores
    half_totals = bal_half_scores + lac_half_scores
    h2_margins = bal_h2_scores - lac_h2_scores
    h2_totals = bal_h2_scores + lac_h2_scores
    q1_margins = bal_q1_scores - lac_q1_scores
    q1_totals = bal_q1_scores + lac_q1_scores

    sim_summary = {
        "n_sims": n_sims,
        "proj_home": float(np.round(np.mean(bal_scores), 1)),
        "proj_away": float(np.round(np.mean(lac_scores), 1)),
        "fair_spread": float(np.round(-np.mean(margins), 1)), # Spread convention: negative means home favored
        "fair_total": float(np.round(np.mean(totals), 1)),
        "home_win_prob": float(np.mean(bal_scores > lac_scores)),
        "away_win_prob": float(np.mean(lac_scores > bal_scores)),
        "tie_prob": float(np.mean(bal_scores == lac_scores)),
        "half_proj_home": float(np.round(np.mean(bal_half_scores), 1)),
        "half_proj_away": float(np.round(np.mean(lac_half_scores), 1)),
        "half_fair_total": float(np.round(np.mean(half_totals), 1)),
        "half_home_win_p": float(np.mean(bal_half_scores > lac_half_scores)),
        "half_away_win_p": float(np.mean(lac_half_scores > bal_half_scores)),
        "half_push_p": float(np.mean(bal_half_scores == lac_half_scores)),
        "q1_proj_home": float(np.round(np.mean(bal_q1_scores), 1)),
        "q1_proj_away": float(np.round(np.mean(lac_q1_scores), 1)),
        "q1_home_win_p": float(np.mean(bal_q1_scores > lac_q1_scores)),
        "q1_away_win_p": float(np.mean(lac_q1_scores > bal_q1_scores)),
        "key_numbers": {
            "margin_3": float(np.mean(np.abs(margins) == 3)),
            "margin_6": float(np.mean(np.abs(margins) == 6)),
            "margin_7": float(np.mean(np.abs(margins) == 7)),
            "margin_10": float(np.mean(np.abs(margins) == 10)),
            "margin_14": float(np.mean(np.abs(margins) == 14)),
        },
        "bal_scores": bal_scores,
        "lac_scores": lac_scores,
        "bal_half_scores": bal_half_scores,
        "lac_half_scores": lac_half_scores,
        "bal_h2_scores": bal_h2_scores,
        "lac_h2_scores": lac_h2_scores,
        "bal_q1_scores": bal_q1_scores,
        "lac_q1_scores": lac_q1_scores,
        "margins": margins,
        "totals": totals,
        "half_margins": half_margins,
        "half_totals": half_totals,
        "h2_margins": h2_margins,
        "h2_totals": h2_totals,
        "q1_margins": q1_margins,
        "q1_totals": q1_totals,
    }

    return sim_summary


def evaluate_market_lines(sim_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Evaluate all live market quotes for LAC @ BAL against 50k simulations with strict scope matching."""
    games_json_path = REPO_ROOT / "data" / "NFL" / "normalized" / "nfl_games_2026-11-16.json"
    with open(games_json_path, "r", encoding="utf-8") as f:
        games_data = json.load(f)

    records = games_data.get("records", [])
    
    bal_scores = sim_data["bal_scores"]
    lac_scores = sim_data["lac_scores"]
    margins = sim_data["margins"] # BAL - LAC
    totals = sim_data["totals"]
    
    bal_half = sim_data["bal_half_scores"]
    lac_half = sim_data["lac_half_scores"]
    half_margins = sim_data["half_margins"]
    half_totals = sim_data["half_totals"]

    bal_h2 = sim_data["bal_h2_scores"]
    lac_h2 = sim_data["lac_h2_scores"]
    h2_margins = sim_data["h2_margins"]
    h2_totals = sim_data["h2_totals"]

    bal_q1 = sim_data["bal_q1_scores"]
    lac_q1 = sim_data["lac_q1_scores"]
    q1_margins = sim_data["q1_margins"]
    q1_totals = sim_data["q1_totals"]

    evaluated_candidates = []

    for r in records:
        market_type = r.get("market_type")
        market = r.get("market")
        selection = r.get("selection")
        team = r.get("team")
        line = r.get("line")
        scope = (r.get("scope") or "full_game").lower().strip()
        books = r.get("books", [])

        if not books:
            continue

        # Map distribution arrays by scope
        if scope in ["full_game", "none", ""]:
            cur_bal = bal_scores
            cur_lac = lac_scores
            cur_margins = margins
            cur_totals = totals
        elif scope == "first_half":
            cur_bal = bal_half
            cur_lac = lac_half
            cur_margins = half_margins
            cur_totals = half_totals
        elif scope == "second_half":
            cur_bal = bal_h2
            cur_lac = lac_h2
            cur_margins = h2_margins
            cur_totals = h2_totals
        elif scope in ["first_quarter", "q1"]:
            cur_bal = bal_q1
            cur_lac = lac_q1
            cur_margins = q1_margins
            cur_totals = q1_totals
        else:
            continue

        for b in books:
            book_name = b.get("book")
            odds = b.get("odds")
            if odds is None:
                continue

            # Model probability calculation
            p_win = 0.0
            p_push = 0.0

            if market == "ML":
                if team == "BAL":
                    p_win = float(np.mean(cur_bal > cur_lac))
                    p_push = float(np.mean(cur_bal == cur_lac))
                elif team == "LAC":
                    p_win = float(np.mean(cur_lac > cur_bal))
                    p_push = float(np.mean(cur_bal == cur_lac))

            elif market == "SPREAD":
                if team == "BAL":
                    p_win = float(np.mean(cur_margins > -line))
                    p_push = float(np.mean(cur_margins == -line))
                elif team == "LAC":
                    p_win = float(np.mean(-cur_margins > -line))
                    p_push = float(np.mean(-cur_margins == -line))

            elif market == "TOTAL":
                if "Over" in selection:
                    p_win = float(np.mean(cur_totals > line))
                    p_push = float(np.mean(cur_totals == line))
                elif "Under" in selection:
                    p_win = float(np.mean(cur_totals < line))
                    p_push = float(np.mean(cur_totals == line))

            elif market == "POINTS" and market_type == "TEAM_PROP":
                cur_team_pts = cur_bal if team == "BAL" else cur_lac
                if "Over" in selection:
                    p_win = float(np.mean(cur_team_pts > line))
                    p_push = float(np.mean(cur_team_pts == line))
                elif "Under" in selection:
                    p_win = float(np.mean(cur_team_pts < line))
                    p_push = float(np.mean(cur_team_pts == line))

            else:
                continue

            ev_per_unit, expected_roi, breakeven_p = calculate_ev_roi(p_win, odds, p_push)
            edge = p_win - breakeven_p
            fair_odds = prob_to_american(p_win)
            quarter_kelly = calculate_quarter_kelly(p_win, odds, p_push, max_stake=0.01)

            # Determine category hurdle
            if market in ["ML", "SPREAD", "TOTAL"] and scope in ["full_game", "none", ""]:
                min_roi = 3.0
                cat = "Main"
            else:
                min_roi = 4.0
                cat = "Derivative"

            # Filter outlier / prediction market non-liquid lines
            is_reg = book_name in REGULATED_BOOKS
            qualifies = (expected_roi >= min_roi) and (edge >= 0.02) and is_reg

            evaluated_candidates.append({
                "matchup": "LAC @ BAL",
                "category": cat,
                "market": market,
                "market_type": market_type,
                "selection": selection,
                "team": team,
                "line": line,
                "odds": odds,
                "sportsbook": book_name,
                "scope": scope,
                "model_prob": float(np.round(p_win, 4)),
                "push_prob": float(np.round(p_push, 4)),
                "breakeven_prob": float(np.round(breakeven_p, 4)),
                "edge": float(np.round(edge, 4)),
                "ev_per_unit": float(np.round(ev_per_unit, 4)),
                "expected_roi": float(np.round(expected_roi, 2)),
                "model_fair_odds": fair_odds,
                "stake": float(np.round(quarter_kelly, 4)),
                "is_regulated": is_reg,
                "qualifies": qualifies
            })

    return evaluated_candidates


def main() -> int:
    print("[1/5] Running 50,000 possession Monte Carlo simulations for LAC @ BAL...")
    sim_data = run_drive_monte_carlo(n_sims=50000, seed=20261116)
    print(f"      Simulations complete: Projected Score LAC {sim_data['proj_away']} @ BAL {sim_data['proj_home']}")
    print(f"      Fair Spread: BAL {sim_data['fair_spread']} | Fair Total: {sim_data['fair_total']}")
    print(f"      Win Probs: BAL {sim_data['home_win_prob']:.1%} | LAC {sim_data['away_win_prob']:.1%}")

    print("[2/5] Evaluating live sportsbook market lines with scope segregation...")
    evaluated_lines = evaluate_market_lines(sim_data)
    print(f"      Total quotes evaluated: {len(evaluated_lines)}")

    # Load validated player props from run bundle
    run_bundle_props_path = REPO_ROOT / "data" / "NFL" / "runs" / "2026-11-16-20261116T052132Z-0e848c5b" / "nfl_best_bets.json"
    with open(run_bundle_props_path, "r", encoding="utf-8") as f:
        props_bundle = json.load(f)

    validated_props = [p for p in props_bundle.get("picks", []) if p.get("verdict") == "VALIDATED"]
    provisional_props = [p for p in props_bundle.get("picks", []) if p.get("verdict") == "PROVISIONAL"]
    rejected_props = [p for p in props_bundle.get("picks", []) if p.get("verdict") == "REJECTED"]

    print(f"      Props loaded: {len(validated_props)} VALIDATED, {len(provisional_props)} PROVISIONAL, {len(rejected_props)} REJECTED")

    # Combine all candidate edges
    qualifying_game_lines = [c for c in evaluated_lines if c["qualifies"]]
    qualifying_game_lines.sort(key=lambda x: x["expected_roi"], reverse=True)
    print(f"      Qualifying regulated game lines (+EV): {len(qualifying_game_lines)}")

    # Clean sim_data for serialization (remove large numpy arrays)
    sim_summary_clean = {k: v for k, v in sim_data.items() if not isinstance(v, np.ndarray)}

    output_payload = {
        "slate_date": "2026-11-16",
        "matchup": "LAC @ BAL",
        "week": "NFL Week 11 (Monday Night Football)",
        "sim_summary": sim_summary_clean,
        "evaluated_quotes_count": len(evaluated_lines) + len(props_bundle.get("picks", [])),
        "qualifying_game_lines": qualifying_game_lines,
        "validated_props": validated_props,
        "provisional_props_count": len(provisional_props),
        "rejected_props_count": len(rejected_props),
    }

    out_file = REPO_ROOT / "data" / "NFL" / "runs" / "nfl_mnf_execution_v2_latest.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(output_payload, f, indent=2)

    print(f"[3/5] Saved execution JSON to {out_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
