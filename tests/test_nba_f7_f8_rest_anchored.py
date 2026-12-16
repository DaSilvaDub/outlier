"""Unit tests for rest/B2B deltas, injury offensive total deltas, and gate_on_anchored."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import numpy as np

from outlier_nba import slate_report, team_run
from outlier_nba.ingest.espn_slate import BookLines, SlateGame
from outlier_nba.ratings.possessions import TEAM_INDEX


def test_rest_days_and_efficiency_delta() -> None:
    slate = "2026-12-16"
    slate_ord = date.fromisoformat(slate).toordinal()
    bos = TEAM_INDEX["BOS"]
    orl = TEAM_INDEX["ORL"]
    ds = SimpleNamespace(
        day=np.array([slate_ord - 1, slate_ord - 4], dtype=np.int64),
        home=np.array([bos, orl], dtype=np.int64),
        away=np.array([orl, bos], dtype=np.int64),
    )
    # Played yesterday (slate_ord - 1) -> 0 rest days -> -1.2 B2B penalty
    assert team_run.team_rest_days(ds, "BOS", slate) == 0
    assert team_run.rest_efficiency_delta(0) == -1.2
    assert team_run.rest_efficiency_delta(3) == 0.3
    assert team_run.rest_efficiency_delta(1) == 0.0


def test_ctg_team_adjustments_produces_offensive_total_delta() -> None:
    receipt = {"teams": {"ORL": {"net_rating_change": -6.0, "players": [{"player": "Paolo Banchero"}]}}}
    net, off, modeled = slate_report._ctg_team_adjustments(receipt, "ORL")
    assert net == -6.0
    assert off == -2.7
    assert "paolo banchero" in modeled

    net_pos, off_pos, _ = slate_report._ctg_team_adjustments({"teams": {"CLE": {"net_rating_change": 1.0, "players": []}}}, "CLE")
    assert net_pos == 1.0
    assert off_pos == 0.0


def test_gate_on_anchored_filters_implausible_raw_edge_to_anchored_ev() -> None:
    now = datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc)
    tip = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)
    ln = BookLines(
        book="DraftKings", source="Outlier", sp_home_line=-1.5, sp_home_odds=-110, sp_away_odds=-110,
        tot_line=216.5, tot_over_odds=-110, tot_under_odds=-110, ml_home=-120, ml_away=100,
        captured_at=now.isoformat(),
    )
    game = SlateGame(
        event_id="e1", tip=tip, status="STATUS_SCHEDULED", home="ORL", away="CLE",
        neutral=False, lines=ln, all_lines=(ln,),
    )
    # 66% Over prob -> ~+26% raw EV (fails F7/F8), but anchored (17.5% model weight -> ~52.8% prob) -> +0.8%..+2.5% EV
    home_scores = np.array([[115.0] * 660 + [100.0] * 340])
    away_scores = np.array([[110.0] * 660 + [105.0] * 340])
    draws = SimpleNamespace(
        home=home_scores,
        away=away_scores,
        ot=np.zeros((1, 1000), dtype=bool),
        poss=np.full((1, 1000), 100.0),
    )

    raw_cands = slate_report.evaluate_game(draws, game, (), (), now=now, cfg=slate_report.SlateConfig(gate_on_anchored=False))
    raw_over = next(c for c in raw_cands if c.market == "TOTAL" and c.side == "OVER")
    assert any(f.startswith("F7 ") for f in raw_over.fails)
    assert any(f.startswith("F8 ") for f in raw_over.fails)

    anc_cands = slate_report.evaluate_game(draws, game, (), (), now=now, cfg=slate_report.SlateConfig(gate_on_anchored=True))
    anc_over = next(c for c in anc_cands if c.market == "TOTAL" and c.side == "OVER")
    assert not any(f.startswith("F7 ") for f in anc_over.fails)
    assert not any(f.startswith("F8 ") for f in anc_over.fails)
