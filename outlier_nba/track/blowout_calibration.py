"""Blowout risk versus the closing spread, from the CTG Game Summary store - behind a gate.

Question: does the size of CTG's quoted spread predict whether CTG filtered garbage time out of
the game, better than the plain base rate, **out of sample**? If it does, the fitted curve is a
usable pre-game prior for starter-minutes risk. If it does not, nothing downstream may use it.

Design (pre-registered before any real data was fit; change the constants only with a ruling):

* Target: ``garbage_sec >= MIN_GARBAGE_SEC`` (two minutes) for the game. A real email shows why a
  floor is needed: "0:15 of garbage time" is a 15-second tail, not a blowout. A missing "garbage time" line is read as *none*
  (``null_as_zero=True``): the email prints the line only when time was filtered, which the
  Phase 1 fixtures support but real history has not yet confirmed. The report counts the games
  where that assumption was applied so it can be audited.
* Feature: the quoted spread's size ``fav_by`` (the email's favourite handicap).
* Model: one-feature logistic regression, light L2 on the slope.
* Walk-forward: for each game day, fit on games with an earlier game date only (refit at most
  every ``REFIT_DAYS``), predict that day, never look ahead.
* Gate: ``PASS`` needs at least ``MIN_TEST`` out-of-sample games, a Brier score better than the
  base rate on average, and a paired improvement of at least ``MIN_T`` standard errors.
  Otherwise ``FAIL`` (enough data, no lift) or ``INSUFFICIENT`` (too little data).

A PASS is permission to *study* the curve in a minutes model, not a wiring change: nothing here
reaches pricing, a pack or the desk. Games whose numbers disagree (``suspect``) are excluded.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np

from outlier_nba.ingest.ctg_summary import StoredGame

MIN_GARBAGE_SEC = 120  # a game counts as a blowout only with >= 2 minutes of filtered garbage time
MIN_TRAIN = 150  # games needed before the first out-of-sample prediction
MIN_TEST = 200  # out-of-sample games needed for any verdict other than INSUFFICIENT
MIN_T = 2.0  # paired Brier improvement in standard errors
REFIT_DAYS = 7
L2 = 1.0
_EPS = 1e-6
BUCKETS = ((0.0, 3.0), (3.0, 6.0), (6.0, 9.0), (9.0, 12.0), (12.0, 99.0))
CAVEAT = (
    "Spread is of unknown book and time; a missing garbage-time line is read as none. A PASS only "
    "permits studying the curve in a minutes model. Nothing here reaches pricing or the desk."
)


@dataclass(frozen=True)
class Sample:
    day: date
    spread: float  # size of the quoted handicap (>= 0)
    garbage: bool
    garbage_sec: int


@dataclass(frozen=True)
class Fit:
    mu: float
    sd: float
    b0: float
    b1: float

    def predict(self, spread: float) -> float:
        z = (spread - self.mu) / self.sd
        return float(1.0 / (1.0 + math.exp(-(self.b0 + self.b1 * z))))


def samples_from_games(
    games: Sequence[StoredGame], *, null_as_zero: bool = True
) -> tuple[list[Sample], dict[str, int]]:
    """Usable samples and a count of what was dropped or assumed."""
    counts = {"games": len(games), "suspect": 0, "no_spread": 0, "null_garbage_assumed_zero": 0,
              "null_garbage_dropped": 0}  # fmt: skip
    out: list[Sample] = []
    for g in games:
        if g.suspect:
            counts["suspect"] += 1
        elif g.fav_by is None:
            counts["no_spread"] += 1
        elif g.garbage_sec is None and not null_as_zero:
            counts["null_garbage_dropped"] += 1
        else:
            if g.garbage_sec is None:
                counts["null_garbage_assumed_zero"] += 1
            secs = g.garbage_sec or 0
            out.append(Sample(g.game_date, float(g.fav_by), secs >= MIN_GARBAGE_SEC, secs))
    return sorted(out, key=lambda s: s.day), counts


def fit_logistic(spreads: Sequence[float], ys: Sequence[bool]) -> Fit:
    """Newton-Raphson logistic fit on a standardised feature; L2 on the slope only."""
    x = np.asarray(spreads, dtype=float)
    y = np.asarray(ys, dtype=float)
    mu = float(x.mean())
    sd = float(x.std()) or 1.0
    design = np.column_stack([np.ones_like(x), (x - mu) / sd])
    beta = np.zeros(2)
    ridge = np.diag([0.0, L2])
    for _ in range(50):
        p = 1.0 / (1.0 + np.exp(-design @ beta))
        grad = design.T @ (p - y) + ridge @ beta
        hess = design.T @ (design * (p * (1.0 - p))[:, None]) + ridge + 1e-9 * np.eye(2)
        step = np.linalg.solve(hess, grad)
        beta -= step
        if float(np.abs(step).max()) < 1e-8:
            break
    return Fit(mu, sd, float(beta[0]), float(beta[1]))


def _clip(p: float) -> float:
    return min(max(p, _EPS), 1.0 - _EPS)


def walk_forward(
    samples: Sequence[Sample],
    *,
    min_train: int = MIN_TRAIN,
    refit_days: int = REFIT_DAYS,
) -> list[tuple[Sample, float, float]]:
    """``(sample, model_p, base_p)`` for every out-of-sample game; training is strictly earlier days."""
    by_day: dict[date, list[Sample]] = defaultdict(list)
    for s in samples:
        by_day[s.day].append(s)
    history: list[Sample] = []
    fit: Fit | None = None
    fitted_on: date | None = None
    out: list[tuple[Sample, float, float]] = []
    for day in sorted(by_day):
        if len(history) >= min_train and len({s.garbage for s in history}) == 2:
            if fit is None or fitted_on is None or (day - fitted_on).days >= refit_days:
                fit = fit_logistic([s.spread for s in history], [s.garbage for s in history])
                fitted_on = day
            base = sum(s.garbage for s in history) / len(history)  # base rate: same history
            if fit is not None:
                out.extend((s, _clip(fit.predict(s.spread)), _clip(base)) for s in by_day[day])
        history.extend(by_day[day])
    return out


def gate(preds: Sequence[tuple[Sample, float, float]]) -> dict[str, Any]:
    """Pre-registered verdict on the out-of-sample predictions."""
    n = len(preds)
    if n == 0:
        return {"verdict": "INSUFFICIENT", "n_test": 0, "reason": "no out-of-sample games"}
    model = np.array([(p - float(s.garbage)) ** 2 for s, p, _ in preds])
    base = np.array([(b - float(s.garbage)) ** 2 for s, _, b in preds])
    diff = base - model  # positive: the model beat the base rate
    mean = float(diff.mean())
    se = float(diff.std(ddof=1) / math.sqrt(n)) if n > 1 else 0.0
    t = mean / se if se > 0 else 0.0
    ll_model = -float(np.mean([math.log(p if s.garbage else 1 - p) for s, p, _ in preds]))
    ll_base = -float(np.mean([math.log(b if s.garbage else 1 - b) for s, _, b in preds]))
    if n < MIN_TEST:
        verdict = "INSUFFICIENT"
    elif mean > 0 and t >= MIN_T:
        verdict = "PASS"
    else:
        verdict = "FAIL"
    return {
        "verdict": verdict, "n_test": n, "brier_model": round(float(model.mean()), 5),
        "brier_base": round(float(base.mean()), 5), "brier_gain": round(mean, 5),
        "paired_t": round(t, 3), "logloss_model": round(ll_model, 5),
        "logloss_base": round(ll_base, 5),
        "thresholds": {"min_test": MIN_TEST, "min_t": MIN_T, "min_train": MIN_TRAIN},
    }  # fmt: skip


def reliability(
    preds: Sequence[tuple[Sample, float, float]], bins: int = 5
) -> list[dict[str, Any]]:
    """Predicted versus observed garbage-time rate, out of sample, in equal-count bins."""
    ordered = sorted(preds, key=lambda t: t[1])
    out = []
    for i in range(bins):
        chunk = ordered[i * len(ordered) // bins : (i + 1) * len(ordered) // bins]
        if chunk:
            out.append({
                "n": len(chunk),
                "mean_predicted": round(sum(p for _, p, _ in chunk) / len(chunk), 4),
                "observed": round(sum(s.garbage for s, _, _ in chunk) / len(chunk), 4),
            })  # fmt: skip
    return out


def bucket_table(samples: Sequence[Sample]) -> list[dict[str, Any]]:
    """Raw garbage-time rate and average filtered minutes by spread size (descriptive, in-sample)."""
    rows = []
    for lo, hi in BUCKETS:
        chunk = [s for s in samples if lo <= s.spread < hi]
        if chunk:
            rows.append({
                "spread": f"{lo:g}-{hi:g}" if hi < 99 else f"{lo:g}+",
                "n": len(chunk),
                "garbage_rate": round(sum(s.garbage for s in chunk) / len(chunk), 4),
                "avg_garbage_min": round(sum(s.garbage_sec for s in chunk) / len(chunk) / 60, 2),
            })  # fmt: skip
    return rows


def report(games: Sequence[StoredGame], *, null_as_zero: bool = True) -> dict[str, Any]:
    """Full JSON-ready report: coverage, gate verdict, reliability, buckets, and the curve."""
    samples, counts = samples_from_games(games, null_as_zero=null_as_zero)
    preds = walk_forward(samples)
    out: dict[str, Any] = {
        "caveat": CAVEAT,
        "coverage": {**counts, "usable": len(samples)},
        "gate": gate(preds),
        "reliability_out_of_sample": reliability(preds),
        "by_spread_bucket_in_sample": bucket_table(samples),
        "curve": None,
    }
    if len(samples) >= 2 and len({s.garbage for s in samples}) == 2:
        fit = fit_logistic([s.spread for s in samples], [s.garbage for s in samples])
        out["curve"] = {
            "slope_per_point_of_spread": round(fit.b1 / fit.sd, 4),
            "p_garbage_at": {str(x): round(fit.predict(x), 4) for x in (2.5, 5.5, 8.5, 11.5, 14.5)},
            "note": "fit on all data for inspection; only the walk-forward gate counts as evidence",
        }
    return out


def _rate(k: int, n: int) -> float | None:
    return round(k / n, 4) if n else None


def null_audit(games: Sequence[StoredGame]) -> dict[str, Any]:
    """Is a missing garbage-time line really "none"? Descriptive only; nothing here is a gate.

    Three reads: null rate by spread bucket (should fall as spreads shrink if nulls are real
    zeros), null rate by month (a step change means a format artifact), and null games whose
    final margin is as large as margins that do carry garbage time (contradicting "none").
    """
    usable = [g for g in games if not g.suspect and g.fav_by is not None]
    margin = {id(g): abs(g.home_pts - g.away_pts) for g in usable}
    nulls = [g for g in usable if g.garbage_sec is None]
    with_gt = sorted(margin[id(g)] for g in usable if (g.garbage_sec or 0) >= MIN_GARBAGE_SEC)

    by_bucket = []
    for lo, hi in BUCKETS:
        chunk = [g for g in usable if lo <= (g.fav_by or 0.0) < hi]
        if chunk:
            k = sum(g.garbage_sec is None for g in chunk)
            by_bucket.append({"spread": f"{lo:g}-{hi:g}" if hi < 99 else f"{lo:g}+", "n": len(chunk),
                              "null_rate": _rate(k, len(chunk))})  # fmt: skip

    months: dict[str, list[int]] = {}
    for g in usable:
        m = months.setdefault(g.game_date.strftime("%Y-%m"), [0, 0])
        m[0] += 1
        m[1] += g.garbage_sec is None
    by_month = [{"month": k, "n": v[0], "null_rate": _rate(v[1], v[0])} for k, v in sorted(months.items())]  # fmt: skip

    # 10th percentile final margin among games that did print >= MIN_GARBAGE_SEC of garbage time
    p10 = with_gt[len(with_gt) // 10] if with_gt else None
    contradicting = [g for g in nulls if p10 is not None and margin[id(g)] >= p10]
    return {
        "n_usable": len(usable),
        "n_null": len(nulls),
        "null_rate": _rate(len(nulls), len(usable)),
        "by_spread_bucket": by_bucket,
        "by_month": by_month,
        "p10_margin_of_games_with_garbage": p10,
        "null_games_with_margin_at_least_p10": len(contradicting),
        "null_games_contradicting_none_share": _rate(len(contradicting), len(nulls)),
        "read_me": (
            "Nulls look like real zeros if null_rate rises as the spread shrinks, is steady "
            "across months, and few null games have blowout-sized margins. A step change in "
            "by_month is a format artifact: rerun the gate from after the step."
        ),
    }
