"""Unit tests for the NBA Master Report Over/Under rankings and Top Player Prop Overs staple."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from outlier_nba.game_scripts import build_game_scripts
from outlier_nba.ingest.espn_slate import BookLines, InjuryNote
from outlier_nba.prop_over_staple import build_top_prop_overs
from outlier_nba.slate_render import render_markdown
from outlier_nba.slate_report import Candidate, GameProjection, Portfolio, SlateConfig, SlateResult


def _make_boxes_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE player_games ("
        "game_id TEXT, athlete_id TEXT, season TEXT, season_type TEXT, start_utc TEXT, "
        "home TEXT, away TEXT, team TEXT, name TEXT, position TEXT, starter INTEGER, "
        "played INTEGER, reason TEXT, minutes REAL, pts INTEGER, fgm INTEGER, fga INTEGER, "
        "fg3m INTEGER, fg3a INTEGER, ftm INTEGER, fta INTEGER, reb INTEGER, ast INTEGER, "
        "tov INTEGER, stl INTEGER, blk INTEGER, oreb INTEGER, dreb INTEGER, pf INTEGER, plus_minus INTEGER)"
    )
    # 10 games for Active Star (all > 25 pts, > 6 reb, > 5 ast -> 100% hit on PRA 32.5, PTS 20.5, REB 5.5, AST 4.5)
    for i in range(10):
        day = f"2026-12-{12 - i:02d}T00:00:00+00:00"
        conn.execute(
            "INSERT INTO player_games VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"g{i}", "1", "2026-27", "reg", day, "OKC", "TOR", "TOR", "Active Star", "SF", 1, 1, "", 35.0, 28, 10, 20, 2, 5, 6, 7, 8, 6, 2, 1, 1, 2, 6, 2, 5),
        )
        conn.execute(
            "INSERT INTO player_games VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"g{i}", "2", "2026-27", "reg", day, "OKC", "TOR", "TOR", "Injured Player", "PF", 1, 1, "", 35.0, 30, 10, 20, 2, 5, 8, 9, 10, 7, 2, 1, 1, 2, 8, 2, 5),
        )
    conn.commit()
    conn.close()


def _make_result() -> SlateResult:
    now = datetime(2026, 12, 13, 17, 0, tzinfo=timezone.utc)
    tip = datetime(2026, 12, 13, 20, 30, tzinfo=timezone.utc)
    ln1 = BookLines(book="DraftKings", source="Outlier", sp_home_line=-4.5, sp_home_odds=-110, sp_away_odds=-110, tot_line=220.5, tot_over_odds=-110, tot_under_odds=-110, ml_home=-180, ml_away=155, captured_at=now.isoformat())
    ln2 = BookLines(book="DraftKings", source="Outlier", sp_home_line=3.5, sp_home_odds=-110, sp_away_odds=-110, tot_line=230.5, tot_over_odds=-110, tot_under_odds=-110, ml_home=140, ml_away=-165, captured_at=now.isoformat())
    g1 = GameProjection(
        event_id="e1", tip=tip, status="STATUS_SCHEDULED", started=False, home="OKC", away="TOR",
        lines=ln1, all_lines=(ln1,), home_pts=114.0, away_pts=111.0, margin_mean=3.0, margin_sd=14.0,
        total_mean=225.0, total_sd=18.5, total_p10=201.0, total_p90=249.0, p_home=0.59, p_ot=0.04, poss=99.5,
        injuries_away=(InjuryNote(player="Injured Player", status="Questionable", note="Knee", reported=now),),
    )
    g2 = GameProjection(
        event_id="e2", tip=tip, status="STATUS_SCHEDULED", started=False, home="SAC", away="NOP",
        lines=ln2, all_lines=(ln2,), home_pts=114.0, away_pts=115.0, margin_mean=-1.0, margin_sd=14.0,
        total_mean=229.0, total_sd=18.5, total_p10=205.0, total_p90=253.0, p_home=0.47, p_ot=0.04, poss=101.0,
    )
    cands = (
        Candidate(event_id="e1", game="TOR@OKC", market="TOTAL", side="OVER", team="OVER", line=220.5, odds=-110, decimal=1.909, p_model=0.58, p_push=0.0, p_win=0.58, p_market=0.50, edge=0.10, edge_stress=0.06, edge_blend=-0.01, fair_odds=-138, breakeven=223.5, kelly_units=2.5, units_raw=2.5, units=0.0, overround=1.048, fails=(), book="DraftKings"),
        Candidate(event_id="e1", game="TOR@OKC", market="TOTAL", side="UNDER", team="UNDER", line=220.5, odds=-110, decimal=1.909, p_model=0.42, p_push=0.0, p_win=0.42, p_market=0.50, edge=-0.18, edge_stress=-0.22, edge_blend=-0.06, fair_odds=138, breakeven=None, kelly_units=0.0, units_raw=0.0, units=0.0, overround=1.048, fails=("F6",), book="DraftKings"),
        Candidate(event_id="e2", game="NOP@SAC", market="TOTAL", side="OVER", team="OVER", line=230.5, odds=-110, decimal=1.909, p_model=0.47, p_push=0.0, p_win=0.47, p_market=0.50, edge=-0.09, edge_stress=-0.13, edge_blend=-0.04, fair_odds=113, breakeven=None, kelly_units=0.0, units_raw=0.0, units=0.0, overround=1.048, fails=("F6",), book="DraftKings"),
        Candidate(event_id="e2", game="NOP@SAC", market="TOTAL", side="UNDER", team="UNDER", line=230.5, odds=-110, decimal=1.909, p_model=0.53, p_push=0.0, p_win=0.53, p_market=0.50, edge=0.02, edge_stress=-0.02, edge_blend=-0.01, fair_odds=-113, breakeven=None, kelly_units=0.5, units_raw=0.5, units=0.0, overround=1.048, fails=("F9",), book="DraftKings"),
    )
    return SlateResult(
        day="2026-12-13",
        run_utc=now,
        config=SlateConfig(n_draws=1000, seed=1),
        state_summary={"games_in_store": 100, "season_games_fitted": 50, "season": "2026-27", "last_result_day": "2026-12-12", "params_source": "test", "noise": {"sigma_margin": 14.0, "sigma_total": 18.5, "sigma_e": 10.5, "rho": 0.11}},
        projections=(g1, g2),
        candidates=cands,
        portfolio=Portfolio(n_bets=0, units=0.0, ev_units=0.0, ev_units_blend=0.0, p_profit=None, p5=None, p50=None, p95=None, worst=None),
        ratings={},
    )


def test_build_top_prop_overs_and_render(tmp_path: Path) -> None:
    db_path = tmp_path / "boxes.sqlite3"
    _make_boxes_db(db_path)

    lu_path = tmp_path / "lineups.json"
    lu_path.write_text(json.dumps({"games": [{"lineups": {"TOR": {"SF": {"player": "Active Star"}}}}]}), encoding="utf-8")

    dvp_path = tmp_path / "dvp.json"
    dvp_path.write_text(json.dumps({"defenseVsPosition": {"SF": [{"team": "OKC", "propAnalysis": {"PTS": {"defRank": 26, "grade": "A", "propEdge": "OVER"}, "REB": {"defRank": 12, "grade": "D", "propEdge": "UNDER"}, "AST": {"defRank": 18, "grade": "B", "propEdge": "SLIGHT OVER"}}}]}}), encoding="utf-8")

    pairs = []
    for mkt, line in [("POINTS_REBOUNDS_ASSISTS", 32.5), ("POINTS", 20.5), ("REBOUNDS", 5.5), ("ASSISTS", 4.5)]:
        for player in ("Active Star", "Injured Player"):
            pairs.append({"book": "CAESARS", "market": mkt, "player": player, "line": line, "sides": {"OVER": {"odds": -115}, "UNDER": {"odds": -115}}})
    price_audit = {"games": {"e1": {"PLAYER_PROP": {"price_pairs": pairs}}}}

    res = _make_result()
    top_props = build_top_prop_overs(price_audit, res, player_boxes_db=db_path, lineups_path=lu_path, dvp_path=dvp_path, top_n=1)
    assert [p["market"] for p in top_props] == ["PRA", "PTS", "REB", "AST"]
    assert all(p["player"] == "Active Star" for p in top_props)
    assert top_props[1]["l10_hit"] == 1.0
    assert "DvP(SF vs OKC): #26 A" in top_props[1]["dvp"]

    res_with_props = SlateResult(**{**res.__dict__, "top_prop_overs": top_props})
    md = render_markdown(res_with_props)
    assert "### Best Games Most Likely to Go OVER" in md
    assert "### Best Games Most Likely to Go UNDER" in md
    assert "## Top Player Prop Overs (Recent Form + Matchup)" in md
    assert "Active Star (TOR, SF*)" in md
    # TOR@OKC should be top OVER and NOP@SAC should be top UNDER
    over_section = md.split("### Best Games Most Likely to Go OVER")[1].split("### Best Games Most Likely to Go UNDER")[0]
    under_section = md.split("### Best Games Most Likely to Go UNDER")[1].split("## C.")[0]
    assert over_section.index("TOR@OKC") < over_section.index("NOP@SAC")
    assert under_section.index("NOP@SAC") < under_section.index("TOR@OKC")


def test_build_top_prop_overs_missing_db_graceful(tmp_path: Path) -> None:
    res = _make_result()
    assert build_top_prop_overs({"games": {"e1": {"PLAYER_PROP": {"price_pairs": []}}}}, res, player_boxes_db=tmp_path / "missing.sqlite3") == ()


def test_build_game_scripts_and_render(tmp_path: Path) -> None:
    db_path = tmp_path / "boxes.sqlite3"
    _make_boxes_db(db_path)
    lu_path = tmp_path / "lineups.json"
    lu_path.write_text(json.dumps({"games": [{"lineups": {"TOR": {"SF": {"player": "Active Star"}}}}]}), encoding="utf-8")

    res = _make_result()
    scripts = build_game_scripts(res, player_boxes_db=db_path, lineups_path=lu_path)
    assert [s["game"] for s in scripts] == ["TOR@OKC", "NOP@SAC"]
    active = next(p for p in scripts[0]["away_top_performers"] if p["player"] == "Active Star")
    assert active["pra_l5"] == 42.0

    md = render_markdown(SlateResult(**{**res.__dict__, "game_scripts": scripts}))
    assert "## Matchup Game Scripts & Top Performers" in md
    assert "### TOR@OKC" in md
    assert "### NOP@SAC" in md
    assert "TOR Top Performers (L5):" in md
    assert "Active Star (SF*, 35.0m): 28.0p / 8.0r / 6.0a (PRA 42.0)" in md


def test_unfinished_scoreboard_cache_is_refetched(tmp_path: Path) -> None:
    from outlier_nba.ingest.espn import EspnCache, Throttle, fetch_scoreboards

    cache = EspnCache(tmp_path / "espn_cache")
    cache.put_scoreboard("20261213", {"events": [{"competitions": [{"status": {"type": {"name": "STATUS_SCHEDULED", "completed": False}}}]}]})
    calls = []

    def fake_fetch(url: str) -> dict:
        calls.append(url)
        return {"events": [{"competitions": [{"status": {"type": {"name": "STATUS_FINAL", "completed": True}}}]}]}

    throttle = Throttle(sleep=lambda _: None)
    made = fetch_scoreboards(["20261213"], cache, fake_fetch, throttle)
    assert made == 1
    assert len(calls) == 1
    # Second call should skip because it is now FINAL
    assert fetch_scoreboards(["20261213"], cache, fake_fetch, throttle) == 0
