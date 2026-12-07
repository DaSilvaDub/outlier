"""Offline tests for the 3-game NBA and 3-week NFL usage & production surge scanners."""

from __future__ import annotations

from types import SimpleNamespace

from outlier_nba import player_model
from outlier_nba.ingest.player_logs import PlayerGame
from outlier_nba.surge_scanner import render_l3_surges, scan_player_surges
from outlier_nfl import usage


def _nfl_row(
    pid: str,
    name: str,
    team: str,
    pos: str,
    week: int,
    *,
    targets: int = 0,
    target_share: float = 0.0,
    receptions: int = 0,
    rec_yds: int = 0,
    carries: int = 0,
    rush_yds: int = 0,
) -> dict[str, str]:
    return {
        "season": "2026",
        "season_type": "REG",
        "week": str(week),
        "game_id": f"2026_{week:02d}_{team}",
        "player_id": pid,
        "player_display_name": name,
        "team": team,
        "position": pos,
        "targets": str(targets),
        "target_share": str(target_share),
        "receptions": str(receptions),
        "receiving_yards": str(rec_yds),
        "carries": str(carries),
        "rushing_yards": str(rush_yds),
    }


def test_nfl_l3_usage_surge_detected_and_joined_with_outlier_props() -> None:
    rows = [
        # Weeks 1-2 baseline: low usage
        _nfl_row("wr1", "Carnell Tate", "CIN", "WR", 1, targets=4, target_share=0.12, receptions=3, rec_yds=28),
        _nfl_row("wr1", "Carnell Tate", "CIN", "WR", 2, targets=5, target_share=0.14, receptions=3, rec_yds=35),
        # Weeks 3-5 L3 surge: target share & yards jump
        _nfl_row("wr1", "Carnell Tate", "CIN", "WR", 3, targets=7, target_share=0.22, receptions=5, rec_yds=69),
        _nfl_row("wr1", "Carnell Tate", "CIN", "WR", 4, targets=6, target_share=0.18, receptions=4, rec_yds=58),
        _nfl_row("wr1", "Carnell Tate", "CIN", "WR", 5, targets=9, target_share=0.26, receptions=7, rec_yds=141),
        # RB1 flat/declining usage (should not appear in surges)
        _nfl_row("rb1", "Flat Back", "CIN", "RB", 1, carries=16, rush_yds=75),
        _nfl_row("rb1", "Flat Back", "CIN", "RB", 2, carries=16, rush_yds=75),
        _nfl_row("rb1", "Flat Back", "CIN", "RB", 3, carries=12, rush_yds=50),
        _nfl_row("rb1", "Flat Back", "CIN", "RB", 4, carries=12, rush_yds=50),
        _nfl_row("rb1", "Flat Back", "CIN", "RB", 5, carries=12, rush_yds=50),
    ]
    profiles = usage.build_profiles(rows, before_week=6)
    wr = profiles["wr1"]
    assert wr.games_l3 == 3
    assert wr.target_share_prior == 0.13
    assert wr.target_share_l3 == 0.22
    assert wr.target_share_delta == 0.09
    assert wr.rec_yds_pg_prior == 31.5
    assert wr.rec_yds_pg_l3 == 89.3

    props = [
        SimpleNamespace(
            player_name="Carnell Tate",
            market="REC_YDS",
            position="OVER",
            line=49.5,
            odds=-110,
            book="DraftKings",
            l5_hit_rate=0.80,
            l10_hit_rate=None,
            season_hit_rate=0.67,
            primary=True,
        )
    ]
    surges = usage.scan_usage_surges(profiles, {"CIN": "ev1"}, props)
    assert len(surges) == 1
    s = surges[0]
    assert s["player"] == "Carnell Tate"
    assert s["best_market"] == "REC_YDS"
    assert s["outlier_line"] == 49.5
    assert s["l3_vs_line"] == 39.8
    assert s["l5_hit_rate"] == 0.80

    sigs = usage.usage_surge_signals(profiles, {}, {"CIN": "ev1"}, props)
    assert len(sigs) == 1
    assert sigs[0].tag == "USAGE_SURGE"
    assert sigs[0].side == "OVER"
    assert sigs[0].volume_adjustment == 0.0
    assert "target_share" in sigs[0].reason
    assert "49.5 line" in sigs[0].reason


def _nba_game(day: str, pid: str, name: str, team: str, mins: float, pts: int, reb: int, ast: int, fg3m: int) -> PlayerGame:
    return PlayerGame(
        game_id=f"{team}_{day}",
        game_date=day,
        player_id=pid,
        name=name,
        team=team,
        minutes=mins,
        pts=pts,
        reb=reb,
        ast=ast,
        fg3m=fg3m,
        possessions=100.0,
    )


def test_nba_l3_surge_scanner_with_price_audit_and_render() -> None:
    rising_history = [
        _nba_game("2026-11-25", "p1", "Rising Guard", "BOS", 24.0, 10, 3, 3, 1),
        _nba_game("2026-11-27", "p1", "Rising Guard", "BOS", 25.0, 12, 3, 4, 1),
        _nba_game("2026-11-29", "p1", "Rising Guard", "BOS", 33.0, 21, 5, 6, 3),
        _nba_game("2026-12-01", "p1", "Rising Guard", "BOS", 34.0, 24, 6, 7, 4),
        _nba_game("2026-12-03", "p1", "Rising Guard", "BOS", 35.0, 22, 5, 6, 3),
    ]
    declining_history = [
        _nba_game("2026-11-25", "p2", "Cooling Wing", "BOS", 32.0, 20, 6, 4, 3),
        _nba_game("2026-11-27", "p2", "Cooling Wing", "BOS", 31.0, 18, 5, 4, 2),
        _nba_game("2026-11-29", "p2", "Cooling Wing", "BOS", 24.0, 10, 3, 2, 1),
        _nba_game("2026-12-01", "p2", "Cooling Wing", "BOS", 22.0, 9, 3, 2, 1),
        _nba_game("2026-12-03", "p2", "Cooling Wing", "BOS", 23.0, 11, 4, 2, 1),
    ]
    price_audit = {
        "games": {
            "g1": {
                "PLAYER_PROP": {
                    "price_pairs": [
                        {
                            "player": "Rising Guard",
                            "market": "POINTS",
                            "line": 16.5,
                            "book": "FanDuel",
                            "sides": {"OVER": {"odds": -115}, "UNDER": {"odds": -105}},
                        }
                    ]
                }
            }
        }
    }

    surges = scan_player_surges(
        [rising_history, declining_history],
        outlier_props=price_audit,
        slate_teams={"BOS"},
    )
    assert len(surges) == 1
    s = surges[0]
    assert s["player"] == "Rising Guard"
    assert s["best_market"] == "PTS"
    assert s["outlier_line"] == 16.5
    assert s["outlier_book"] == "FanDuel"
    assert s["outlier_odds"] == -115
    assert s["l3_hits"] == "3/3"
    assert s["l3_vs_line"] > 5.0

    md = "\n".join(render_l3_surges(surges))
    assert "Last 3 Games — Usage & Production Surges" in md
    assert "Rising Guard" in md
    assert "O 16.5 (-115 FanDuel)" in md

    # Also verify player_model.render_players includes L3 surges when present
    report = {
        "status": "shadow",
        "rows": [],
        "l3_surges": surges,
    }
    assert player_model.render_players(report)[0] == "## Player projections (research only)"
