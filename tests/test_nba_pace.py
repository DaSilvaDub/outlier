"""Unit tests for Huber IRLS outlier resistance in outlier_nba.pace."""

from __future__ import annotations

import math

import numpy as np

from outlier_nba.pace import PacePrior, fit_pace
from outlier_nba.ratings.possessions import Dataset


def _make_dataset(poss48: list[float], days: list[int]) -> Dataset:
    n = len(poss48)
    home = np.array([i % 6 for i in range(n)], dtype=np.int64)
    away = np.array([(i + 1) % 6 for i in range(n)], dtype=np.int64)
    # Keep team 0 in the last game so we can inspect its pace sensitivity.
    home[-1] = 0
    away[-1] = 1
    p = np.asarray(poss48, dtype=np.float64)
    return Dataset(
        games=(),
        home=home,
        away=away,
        hp=np.full(n, 110.0),
        ap=np.full(n, 108.0),
        poss=p,
        poss48=p,
        ot=np.zeros(n, dtype=np.int64),
        neutral=np.zeros(n, dtype=bool),
        stress=np.zeros(n, dtype=bool),
        exact=np.ones(n, dtype=bool),
        stype=np.full(n, 2, dtype=np.int64),
        day=np.asarray(days, dtype=np.int64),
        season=("2026-27",) * n,
    )


def test_huber_irls_downweights_recent_pace_spike() -> None:
    poss = [98.0 + (0.4 if i % 2 == 0 else -0.4) for i in range(29)] + [125.0]
    days = list(range(30))
    ds = _make_dataset(poss, days)
    mask = np.ones(30, dtype=bool)
    kw = dict(now_day=30, lam=20.0, tau=30.0, lam_mu=0.01, lam_po=50.0, prior=PacePrior())

    plain = fit_pace(ds, mask, **kw, irls_iters=0)
    robust = fit_pace(ds, mask, **kw, huber_k=2.0, irls_iters=3)

    pred_plain = math.exp(plain.mean_log(0, 1))
    pred_robust = math.exp(robust.mean_log(0, 1))
    assert pred_robust < pred_plain
    assert abs(pred_robust - 98.0) < abs(pred_plain - 98.0)


def test_huber_irls_matches_plain_ridge_without_outliers() -> None:
    poss = [98.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(20)]
    days = list(range(20))
    ds = _make_dataset(poss, days)
    mask = np.ones(20, dtype=bool)
    kw = dict(now_day=20, lam=20.0, tau=30.0, lam_mu=0.01, lam_po=50.0, prior=PacePrior())

    plain = fit_pace(ds, mask, **kw, irls_iters=0)
    robust = fit_pace(ds, mask, **kw, huber_k=2.0, irls_iters=3)

    assert np.allclose(plain.team, robust.team, atol=1e-6)
    assert abs(plain.mu - robust.mu) < 1e-6
