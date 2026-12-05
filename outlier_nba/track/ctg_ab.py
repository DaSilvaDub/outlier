"""Paired A/B of the ridge fitted on ESPN per-100 versus on CTG per-100 (the Phase 2d decision).

Both arms are built by ``backtest.fit_arm`` with the same seed, draws and starting parameters;
they differ only in ``alt_eff``. Outcomes are always full-game ESPN scores. The comparison is
reported on three windows: every scored game, regular season, and only the scored games that
actually received a CTG target (so the ~10% without one cannot dilute or hide the effect).

Run: ``python -m outlier_nba.track.ctg_ab --seasons 2025-26 --tune-season 2024-25 --ctg-store S
--store G --out result.json`` (add ``--tune`` for the tuned arms). Offline; writes only ``--out``.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from outlier_nba.ratings.model import TeamParams
from outlier_nba.track import backtest, metrics

_ET = ZoneInfo("America/New_York")
RULE_ECE_TOL = 0.005
RULE_TOTAL_BIAS = 0.5


def _arm_stats(ds: Any, sim: Mapping[str, Any], mask: Any) -> dict[str, Any]:
    y = (ds.hp > ds.ap).astype(np.float64)
    p = np.asarray(sim["p_home"])[mask]
    margin = (ds.hp - ds.ap)[mask]
    total = (ds.hp + ds.ap)[mask]
    sm, st = np.asarray(sim["margin"])[mask], np.asarray(sim["total"])[mask]
    return {
        "log_loss": metrics.log_loss(p, y[mask]),
        "brier": metrics.brier(p, y[mask]),
        "ece": metrics.ece(p, y[mask]),
        "margin_mae": metrics.mae(sm, margin),
        "total_mae": metrics.mae(st, total),
        "margin_bias": float(np.mean(sm - margin)),
        "total_bias": float(np.mean(st - total)),
    }


def _window(
    ds_e: Any, sim_e: Mapping[str, Any], ds_c: Any, sim_c: Mapping[str, Any], mask: Any,
    dates: Sequence[str], *, reps: int,
) -> dict[str, Any]:  # fmt: skip
    y = (ds_e.hp > ds_e.ap).astype(np.float64)[mask]
    pe, pc = np.asarray(sim_e["p_home"])[mask], np.asarray(sim_c["p_home"])[mask]
    day = [d for d, keep in zip(dates, mask, strict=True) if keep]
    return {
        "n": int(mask.sum()),
        "espn": _arm_stats(ds_e, sim_e, mask),
        "ctg": _arm_stats(ds_c, sim_c, mask),
        "paired_log_loss_gain_games": metrics.paired_log_loss_diff(pe, pc, y, reps=reps),
        "paired_log_loss_gain_dates": metrics.clustered_log_loss_diff(pe, pc, y, day, reps=reps),
    }


def decide(window: Mapping[str, Any]) -> dict[str, Any]:
    """Pre-registered rules 1, 2 and 4 on one window (rule 3 needs SBRO and is judged apart)."""
    e, c = window["espn"], window["ctg"]
    lo_games = window["paired_log_loss_gain_games"]["ci"][0]
    lo_dates = window["paired_log_loss_gain_dates"]["ci"][0]
    rule1 = bool(lo_games > 0 and lo_dates > 0)
    rule2 = bool(
        c["margin_mae"] <= e["margin_mae"]
        and c["total_mae"] <= e["total_mae"]
        and abs(c["total_bias"]) <= RULE_TOTAL_BIAS
    )
    rule4 = bool(c["ece"] - e["ece"] <= RULE_ECE_TOL)
    return {"rule1_log_loss": rule1, "rule2_mae_and_bias": rule2, "rule4_ece": rule4}


def run_ab(
    games: Sequence[Any],
    alt_eff: Mapping[str, tuple[float, float]],
    *,
    first_scored: str,
    last_scored: str,
    tune_season: str,
    tune: bool,
    n_draws: int = 4000,
    seed: int = 17,
    start_params: TeamParams | None = None,
    reps: int = 2000,
) -> dict[str, Any]:
    """Run both arms and return per-window paired results plus the rule verdicts."""
    kw: dict[str, Any] = {
        "tune_season": tune_season,
        "n_draws": n_draws,
        "seed": seed,
        "start_params": start_params,
        "tune_params": tune,
    }
    ds_e, preds_e, sim_e, params_e, _ = backtest.fit_arm(games, alt_eff=None, **kw)
    ds_c, preds_c, sim_c, params_c, _ = backtest.fit_arm(games, alt_eff=alt_eff, **kw)
    ids = [g.game_id for g in ds_e.games]
    if ids != [g.game_id for g in ds_c.games]:
        raise ValueError("the two arms must score the same games in the same order")
    seasons = np.array(ds_e.season)
    scored = np.isin(
        seasons, [s for s in sorted(set(ds_e.season)) if first_scored <= s <= last_scored]
    )
    ready = preds_e.ready & preds_c.ready
    ok = np.isfinite(np.asarray(sim_e["p_home"])) & np.isfinite(np.asarray(sim_c["p_home"]))
    base = scored & ready & ok
    has_ctg = np.array([g in alt_eff for g in ids])
    dates = [g.start_utc.astimezone(_ET).date().isoformat() for g in ds_e.games]
    windows = {
        "all_scored": base,
        "regular_season": base & (ds_e.stype == 2),
        "ctg_covered": base & has_ctg,
    }
    out: dict[str, Any] = {
        "tuned": tune,
        "n_draws": n_draws,
        "seed": seed,
        "scored_seasons": [s for s in sorted(set(ds_e.season)) if first_scored <= s <= last_scored],
        "params_espn": params_e.to_dict(),
        "params_ctg": params_c.to_dict(),
        "windows": {},
    }
    for name, mask in windows.items():
        if mask.any():
            res = _window(ds_e, sim_e, ds_c, sim_c, mask, dates, reps=reps)
            res["rules"] = decide(res)
            out["windows"][name] = res
    return out


def main(argv: Sequence[str] | None = None) -> int:
    from outlier_nba import ctg_cli, team_run
    from outlier_nba.ingest import espn

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seasons", required=True, help="FIRST or FIRST:LAST scored seasons")
    ap.add_argument("--tune-season", required=True)
    ap.add_argument("--tune", action="store_true", help="tune lam/tau per arm (default: no tune)")
    ap.add_argument("--ctg-store", type=Path, required=True)
    ap.add_argument("--store", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--draws", type=int, default=4000)
    ap.add_argument("--reps", type=int, default=2000)
    ap.add_argument("--min-season-games", type=int, default=400)
    ap.add_argument("--allow-partial", action="store_true")
    args = ap.parse_args(argv)

    first, _, last = args.seasons.partition(":")
    last = last or first
    games = team_run.load_store_games(args.store)
    alt_eff, _report, code = ctg_cli.alt_eff_from_store(
        args.ctg_store,
        games,
        espn.seasons_between(first, last),
        min_season_games=args.min_season_games,
        allow_partial=args.allow_partial,
    )
    if code is not None or alt_eff is None:
        return code or 6
    result = run_ab(
        games,
        alt_eff,
        first_scored=first,
        last_scored=last,
        tune_season=args.tune_season,
        tune=args.tune,
        n_draws=args.draws,
        start_params=TeamParams.from_dict(team_run.load_params()[0].to_dict()),
        reps=args.reps,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True, default=str), encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
