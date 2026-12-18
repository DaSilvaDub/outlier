"""Blowout-vs-spread calibration: fit, walk-forward (no look-ahead), and the pre-registered gate."""

from __future__ import annotations

import argparse
import math
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from outlier_nba import ctg_summary_cli
from outlier_nba.ingest import ctg_summary as cs
from outlier_nba.track import blowout_calibration as bc

FIX = Path(__file__).parent / "fixtures" / "ctg_summary" / "game_summary_2026-12-06.txt"
START = date(2026, 1, 1)


def _games(n: int, p_of_spread, seed: int = 7, per_day: int = 5) -> list[cs.StoredGame]:
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        day = START + timedelta(days=i // per_day)
        spread = float(rng.integers(1, 18)) + 0.5
        garbage = bool(rng.random() < p_of_spread(spread))
        out.append(
            cs.StoredGame(
                day,
                "AAA",
                "BBB",
                100,
                100,
                "BBB",
                spread,
                0,
                0.0,
                150 if garbage else None,
                "",
                datetime(day.year, day.month, day.day, 11, tzinfo=UTC) + timedelta(days=1),
            )
        )
    return out


def _logistic(a: float, b: float):
    return lambda s: 1.0 / (1.0 + math.exp(-(a + b * s)))


def test_fit_recovers_the_direction_and_rough_size_of_the_slope() -> None:
    samples, _ = bc.samples_from_games(_games(3000, _logistic(-2.0, 0.3)))
    fit = bc.fit_logistic([s.spread for s in samples], [s.garbage for s in samples])
    assert fit.predict(15.5) > fit.predict(2.5)
    assert 0.2 < fit.b1 / fit.sd < 0.4
    assert 0.0 < fit.predict(0.5) < 1.0


def test_gate_passes_when_the_spread_really_predicts_blowouts() -> None:
    out = bc.report(_games(1500, _logistic(-2.0, 0.3)))
    assert out["gate"]["verdict"] == "PASS"
    assert out["gate"]["brier_gain"] > 0 and out["gate"]["paired_t"] >= bc.MIN_T
    assert out["curve"]["p_garbage_at"]["14.5"] > out["curve"]["p_garbage_at"]["2.5"]
    observed = [r["observed"] for r in out["reliability_out_of_sample"]]
    assert observed == sorted(observed)  # higher predicted risk, higher observed risk


def test_gate_fails_on_noise_with_enough_data() -> None:
    out = bc.report(_games(1500, lambda _s: 0.3, seed=11))
    assert out["gate"]["n_test"] >= bc.MIN_TEST
    assert out["gate"]["verdict"] == "FAIL"


def test_gate_is_insufficient_without_enough_history() -> None:
    out = bc.report(_games(120, _logistic(-2.0, 0.3)))
    assert out["gate"]["verdict"] == "INSUFFICIENT" and out["gate"]["n_test"] == 0
    mid = bc.report(_games(260, _logistic(-2.0, 0.3)))
    assert mid["gate"]["n_test"] < bc.MIN_TEST
    assert mid["gate"]["verdict"] == "INSUFFICIENT"  # a pretty curve on too few games is not a PASS


def test_walk_forward_trains_only_on_strictly_earlier_days() -> None:
    samples, _ = bc.samples_from_games(_games(400, _logistic(-2.0, 0.3)))
    preds = bc.walk_forward(samples, min_train=100, refit_days=1)
    assert preds
    first_day = preds[0][0].day
    earlier = [s for s in samples if s.day < first_day]
    expect = bc.fit_logistic([s.spread for s in earlier], [s.garbage for s in earlier])
    for sample, p, base in preds:
        if sample.day != first_day:
            break
        assert p == pytest.approx(min(max(expect.predict(sample.spread), 1e-6), 1 - 1e-6))
        assert base == pytest.approx(sum(s.garbage for s in earlier) / len(earlier))
    assert all(s.day >= first_day for s, _, _ in preds)


def test_poisoned_future_cannot_change_an_earlier_prediction() -> None:
    games = _games(600, _logistic(-2.0, 0.3))
    base_preds = bc.walk_forward(bc.samples_from_games(games)[0], min_train=100)
    cutoff = START + timedelta(days=90)
    poisoned = [
        g if g.game_date < cutoff else replace(g, garbage_sec=None if g.garbage_sec else 150)
        for g in games
    ]  # flip every outcome from the cutoff on
    new_preds = bc.walk_forward(bc.samples_from_games(poisoned)[0], min_train=100)
    before = {(s.day, s.spread): p for s, p, _ in base_preds if s.day < cutoff}
    after = {(s.day, s.spread): p for s, p, _ in new_preds if s.day < cutoff}
    assert before and before == after


def test_a_short_garbage_tail_is_not_a_blowout() -> None:
    base = _games(4, lambda _s: 0.5)[0]
    secs = (15, 119, 120, 398)  # "0:15", just under, exactly two minutes, "6:38"
    rows = [replace(base, garbage_sec=s) for s in secs]
    kept, _ = bc.samples_from_games(rows)
    assert [s.garbage for s in kept] == [False, False, True, True]
    assert bc.MIN_GARBAGE_SEC == 120


def test_missing_garbage_line_handling_is_explicit_and_counted() -> None:
    games = _games(50, _logistic(-2.0, 0.3))
    missing = sum(g.garbage_sec is None for g in games)
    assert missing > 0
    kept, counts = bc.samples_from_games(games)
    assert len(kept) == 50 and counts["null_garbage_assumed_zero"] == missing
    dropped, counts = bc.samples_from_games(games, null_as_zero=False)
    assert len(dropped) == 50 - missing and counts["null_garbage_dropped"] == missing


def test_suspect_and_spreadless_games_are_excluded() -> None:
    good, bad, none = _games(3, lambda _s: 0.5)
    bad = replace(bad, suspect="score_margin_mismatch")
    none = replace(none, fav=None, fav_by=None)
    kept, counts = bc.samples_from_games([good, bad, none])
    assert len(kept) == 1 and counts["suspect"] == 1 and counts["no_spread"] == 1


def test_cli_reports_insufficient_on_the_fixture_and_refuses_protected_output(
    tmp_path: Path, capsys
) -> None:
    store = tmp_path / "summary.sqlite3"
    conn = sqlite3.connect(store)
    cs.ensure_summary_schema(conn)
    cs.import_summary(conn, cs.parse_summary(FIX.read_text(encoding="utf-8")))
    conn.close()
    ok = argparse.Namespace(store=store, out=None, drop_null_garbage=False, null_audit=False)
    assert ctg_summary_cli.run_summary_blowout(ok) == ctg_summary_cli.EXIT_OK
    assert '"verdict": "INSUFFICIENT"' in capsys.readouterr().out
    repo = Path(ctg_summary_cli.__file__).resolve().parents[1]
    bad = argparse.Namespace(
        store=store, out=repo / "data" / "x.json", drop_null_garbage=False, null_audit=False
    )
    assert ctg_summary_cli.run_summary_blowout(bad) == ctg_summary_cli.EXIT_REFUSED
    missing = argparse.Namespace(
        store=tmp_path / "none.sqlite3", out=None, drop_null_garbage=False, null_audit=False
    )
    assert ctg_summary_cli.run_summary_blowout(missing) == ctg_summary_cli.EXIT_REFUSED


def _g(day: date, spread: float, margin: int, garbage_sec: int | None) -> cs.StoredGame:
    return cs.StoredGame(
        day, "AAA", "BBB", 100, 100 + margin, "BBB", spread, margin, 0.0, garbage_sec, "",
        datetime(day.year, day.month, day.day, 11, tzinfo=UTC) + timedelta(days=1),
    )  # fmt: skip


def test_null_audit_real_zeros_look_like_real_zeros() -> None:
    d = date(2026, 1, 5)
    close = [_g(d, 2.5, 4, None) for _ in range(20)]  # small spread, close, no line
    blow = [_g(d, 14.5, 30, 400) for _ in range(20)]  # big spread, blowout, line printed
    out = bc.null_audit(close + blow)
    rates = {r["spread"]: r["null_rate"] for r in out["by_spread_bucket"]}
    assert rates["0-3"] == 1.0
    assert rates["12+"] == 0.0
    assert out["p10_margin_of_games_with_garbage"] == 30
    assert out["null_games_with_margin_at_least_p10"] == 0
    assert out["null_games_contradicting_none_share"] == 0.0


def test_null_audit_flags_a_format_step_and_blowout_nulls() -> None:
    early = [_g(date(2025, 11, 3), 12.5, 28, None) for _ in range(10)]  # blowouts, line missing
    late = [_g(date(2026, 3, 3), 12.5, 28, 300) for _ in range(10)]
    out = bc.null_audit(early + late)
    months = {m["month"]: m["null_rate"] for m in out["by_month"]}
    assert months == {"2025-11": 1.0, "2026-03": 0.0}
    assert out["null_games_with_margin_at_least_p10"] == 10
    assert out["null_games_contradicting_none_share"] == 1.0


def test_null_audit_skips_suspect_and_no_spread_games_and_handles_empty() -> None:
    d = date(2026, 1, 5)
    bad = replace(_g(d, 5.5, 10, None), suspect="score_margin_mismatch")
    none_spread = replace(_g(d, 5.5, 10, None), fav_by=None)
    out = bc.null_audit([bad, none_spread])
    assert out["n_usable"] == 0
    assert out["null_rate"] is None
    assert out["p10_margin_of_games_with_garbage"] is None


def test_cli_null_audit_prints_the_audit_not_the_gate(tmp_path: Path, capsys) -> None:
    store = tmp_path / "s.sqlite3"
    conn = sqlite3.connect(store)
    cs.ensure_summary_schema(conn)
    conn.close()
    args = argparse.Namespace(store=store, out=None, drop_null_garbage=False, null_audit=True)
    assert ctg_summary_cli.run_summary_blowout(args) == ctg_summary_cli.EXIT_OK
    out = capsys.readouterr().out
    assert '"n_usable": 0' in out
    assert '"gate"' not in out
