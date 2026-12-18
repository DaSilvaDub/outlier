"""Tests for Outlier player-prop pricing against player_model projections."""

from __future__ import annotations

import pytest

from outlier_nba.player_props import (
    outcome_probabilities,
    price_outlier_props,
    render_prop_board,
)


def test_outcome_probabilities_sum_to_one():
    p_over, p_under, p_push = outcome_probabilities(6.5, 8.0, 12.0)
    assert p_push == 0.0
    assert pytest.approx(p_over + p_under, abs=1e-6) == 1.0
    assert p_over > p_under

    p_over_i, p_under_i, p_push_i = outcome_probabilities(6.0, 6.0, 9.0)
    assert p_push_i > 0.0
    assert pytest.approx(p_over_i + p_under_i + p_push_i, abs=1e-6) == 1.0


def test_price_outlier_props_prices_and_ranks():
    player_report = {
        "rows": [
            {
                "event_id": "401910116",
                "team": "POR",
                "player": "Deni Avdija",
                "games": 21,
                "minutes": 30.2,
                "status": [],
                "method": "ridge",
                "player_views": ["offensive_overview"] * 6,
                "stats": {
                    "PTS": {"mean": 22.3, "variance": 32.5},
                    "REB": {"mean": 6.5, "variance": 8.2},
                    "AST": {"mean": 7.8, "variance": 9.4},
                    "3PM": {"mean": 2.0, "variance": 2.2},
                },
            }
        ]
    }
    market_receipt = {
        "games": {
            "401910116": {
                "PLAYER_PROP": {
                    "price_pairs": [
                        {
                            "book": "FANDUEL",
                            "market": "ASSISTS",
                            "player": "Deni Avdija",
                            "line": 5.5,
                            "sides": {
                                "OVER": {"odds": -115},
                                "UNDER": {"odds": -105},
                            },
                        },
                        {
                            "book": "DRAFTKINGS",
                            "market": "ASSISTS",
                            "player": "Deni Avdija",
                            "line": 5.5,
                            "sides": {
                                "OVER": {"odds": -105},
                                "UNDER": {"odds": -115},
                            },
                        },
                        {
                            "book": "DRAFTKINGS",
                            "market": "POINTS_REBOUNDS_ASSISTS",
                            "player": "Deni Avdija",
                            "line": 33.5,
                            "sides": {
                                "OVER": {"odds": -110},
                                "UNDER": {"odds": -110},
                            },
                        },
                    ]
                }
            }
        }
    }

    board = price_outlier_props(player_report, market_receipt)
    assert board["total_pairs"] == 3
    assert board["matched_pairs"] == 3
    assert len(board["rows"]) == 2
    top = board["rows"][0]
    assert top["market"] == "AST"
    assert top["book"] == "DRAFTKINGS"
    assert top["side"] == "OVER"
    assert top["qualified"] is True
    assert top["ev"] > 0.05

    md = "\n".join(render_prop_board(board))
    assert "Player Prop Value Board" in md
    assert "Deni Avdija" in md
    assert "RESEARCH PASS" in md


def test_slate_player_report_keeps_projections_when_prop_pricing_fails(monkeypatch, capsys):
    """A prop-pricing failure must not discard the projections it was priced against."""
    from outlier_nba import cli, player_model, player_props

    projections = {"status": "shadow", "rows": [{"player": "Deni Avdija"}]}
    monkeypatch.setattr(player_model, "build_player_report", lambda *_, outlier_props: projections)

    def boom(*_, **kwargs):
        raise ZeroDivisionError("bad quote")

    monkeypatch.setattr(player_props, "price_outlier_props", boom)

    out = cli._slate_player_report(object(), None, {"games": {}})
    assert out["status"] == "shadow"
    assert out["rows"] == [{"player": "Deni Avdija"}]
    assert out["prop_board"] == {"status": "unavailable", "error": "ZeroDivisionError"}
    assert "Player prop board unavailable" in capsys.readouterr().err


def test_slate_player_report_reports_projection_failure(monkeypatch, capsys):
    from outlier_nba import cli, player_model

    def boom(*_, **kwargs):
        raise RuntimeError("no logs")

    monkeypatch.setattr(player_model, "build_player_report", boom)

    out = cli._slate_player_report(object(), None, {"games": {}})
    assert out == {"status": "unavailable", "rows": [], "error": "RuntimeError"}
    assert "Player projections unavailable" in capsys.readouterr().err
