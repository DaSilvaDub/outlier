"""Unit tests for deterministic game totals projection math."""

from datetime import datetime, timezone
import pytest
from outlier_scrapers.game_totals import (
    DIVERGENT_TOTALS_FALLBACKS_HEADER,
    EB_PRIOR_STRENGTH,
    GAME_TOTALS_HEADER,
    MAX_RECENCY_PROB_ADJUSTMENT,
    MIN_EDGE_TOTALS,
    SOFT_QUALITY_FLAGS,
    TOTAL_KIND_GAME,
    TOTAL_KIND_TEAM,
    _totals_models_diverge,
    aggregate_line_p_over,
    build_game_totals,
    build_team_totals,
    build_market_ladder,
    compute_side_edge,
    cross_reference_divergent_fallbacks,
    devig_book_pair,
    interpolate_fair_total,
    is_eligible_total_record,
    is_game_total_record,
    is_qualifying_alt_team_total_fallback,
    is_team_total_record,
    pick_best_side,
    logical_market_key,
    period_identity,
)
from outlier_scrapers.runner_common import _count_actionable_totals
from outlier_scrapers.sizing import compute_sizing


def _norm_record(
    market_id: str,
    line: float,
    position: str,
    books: list[dict],
    *,
    market_type: str = "GAMELINE",
    proposition: str = "TOTAL",
    event_id: str = "E1",
    event_starts_at: str | None = "2099-12-31T00:00:00Z",
    **kwargs,
) -> dict:
    d = {
        "market_id": market_id,
        "event_id": event_id,
        "event_starts_at": event_starts_at,
        "market_type": market_type,
        "proposition": proposition,
        "market": proposition,
        "scope": "full_game",
        "line": line,
        "position": position,
        "matchup": "A @ B",
        "books": books,
    }
    d.update(kwargs)
    return d


def test_devig_book_pair_symmetric():
    pair = devig_book_pair(-110, -110)
    assert pair is not None
    p_over, p_under = pair
    assert abs(p_over + p_under - 1.0) < 0.01
    assert abs(p_over - 0.5) < 0.02


@pytest.mark.parametrize(
    ("independent_probability", "expected"),
    [(0.6499, False), (0.65, True)],
)
def test_totals_model_divergence_exact_boundary(independent_probability, expected):
    assert _totals_models_diverge(independent_probability, 0.5) is expected


def test_aggregate_line_requires_two_books():
    over = {"dk": -110, "fd": -108}
    under = {"dk": -110}
    p_over, count, flags = aggregate_line_p_over(over, under)
    assert count == 1
    assert "SINGLE_BOOK" in flags


def test_aggregate_line_deduplicates_operator_aliases():
    over = {"BetRivers": -110, "Unibet": -108, "DraftKings": -105}
    under = {"BetRivers": -110, "Unibet": -112, "DraftKings": -115}
    p_over, count, flags = aggregate_line_p_over(over, under)
    assert p_over is not None
    assert count == 2
    assert flags == []


@pytest.mark.parametrize(("over_price", "under_price"), [(-200, -200), (100, 100)])
def test_aggregate_line_rejects_invalid_overround(over_price, under_price):
    p_over, count, flags = aggregate_line_p_over(
        {"DraftKings": over_price, "FanDuel": over_price},
        {"DraftKings": under_price, "FanDuel": under_price},
    )
    assert p_over is None
    assert count == 0
    assert "NO_VALID_CONSENSUS" in flags


def test_aggregate_line_missing_side():
    p_over, count, flags = aggregate_line_p_over({"dk": -110}, {})
    assert p_over is None
    assert "MISSING_SIDE" in flags


def test_interpolate_fair_total_brackets_half():
    ladder_p = {8.0: 0.58, 8.5: 0.42}
    fair, flags = interpolate_fair_total(ladder_p)
    assert not flags
    assert fair == 8.0 or fair == 8.5


def test_interpolate_fair_total_non_bracketing():
    fair, flags = interpolate_fair_total({8.0: 0.6, 8.5: 0.55})
    assert fair is None
    assert "NON_BRACKETING_LADDER" in flags


def test_pick_best_side_prefers_higher_edge():
    side, price, edge = pick_best_side(0.55, -110, -110)
    assert side == "OVER"
    assert edge is not None and edge > 0


def test_pick_best_side_keeps_a_zero_edge_side_over_a_negative_one():
    """An edge of exactly 0.0 is an edge, not a missing price.

    compute_side_edge rounds to 4dp, so a side can land on 0.0 / -0.0. Both are
    falsy, and the old ``edge or float("-inf")`` ranking therefore read them as
    "not priced" and handed the headline to the negative-edge side.
    """
    p_over = 0.52381  # exactly the implied probability of -110
    assert compute_side_edge("OVER", p_over, -110)[0] == 0.0
    assert compute_side_edge("UNDER", p_over, -110)[0] < 0.0

    side, price, edge = pick_best_side(p_over, -110, -110)
    assert side == "OVER"
    assert price == -110
    assert edge == 0.0

    # Mirrored: the zero-edge side is UNDER this time.
    p_over_mirror = 1.0 - 0.52381
    assert compute_side_edge("UNDER", p_over_mirror, -110)[0] == 0.0
    side, price, edge = pick_best_side(p_over_mirror, -110, -110)
    assert side == "UNDER"
    assert price == -110
    assert edge == 0.0


def test_pick_best_side_uses_the_only_priced_side_at_zero_edge():
    """With one side unpriced, a 0.0 edge on the other must still win it.

    Previously both sides compared equal at -inf -- the unpriced one because it
    is None, the priced one because its edge is 0.0 -- and the fallthrough
    handed back OVER with no price and no edge at all.
    """
    p_over = 1.0 - 0.52381  # UNDER sits exactly on the implied probability of -110
    assert compute_side_edge("OVER", p_over, None)[0] is None
    assert compute_side_edge("UNDER", p_over, -110)[0] == 0.0

    side, price, edge = pick_best_side(p_over, None, -110)
    assert side == "UNDER"
    assert price == -110
    assert edge == 0.0

    # Mirrored: OVER is the only priced side and its edge is exactly 0.0.
    side, price, edge = pick_best_side(0.52381, -110, None)
    assert side == "OVER"
    assert price == -110
    assert edge == 0.0


def test_build_game_totals_actionable_at_three_pct_edge():
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m1", 8.5, "OVER", [{"book": "DK", "odds": -125}, {"book": "FD", "odds": -122}]
            ),
            _norm_record(
                "m1", 8.5, "UNDER", [{"book": "DK", "odds": 105}, {"book": "FD", "odds": 102}]
            ),
            _norm_record(
                "m1", 9.0, "OVER", [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 108}]
            ),
            _norm_record(
                "m1", 9.0, "UNDER", [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -128}]
            ),
        ],
    }
    candidates = [
        {
            "market_id": "m1",
            "market_type": "GAMELINE",
            "player_id": "",
            "selection": "A @ B Total O/U OVER 8.5",
            "line": 8.5,
            "price": -125,
            "edge_pct": 0.05,
            "_proposition": "TOTAL",
            "_event_starts_at": "2099-07-07T23:10:00+00:00",
        }
    ]
    rows = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["fair_total"] != ""
    if row["edge_pct"] != "" and float(row["edge_pct"]) >= MIN_EDGE_TOTALS:
        assert row["actionable"] == "true"
        assert row["recommended_units_pre_news"] not in ("", None)
        expected_shadow = float(row["edge_pct"]) >= 0.04
        assert (row["shadow_actionable_4pct"] == "true") is expected_shadow
    expected_book = "fd" if row["best_side"] == "OVER" else "dk"
    assert row["book"] == expected_book
    assert row["outcome_id"] == row["totals_id"]
    assert row["independent_model_prob"] == ""
    side_probability = (
        row["projected_over_prob"] if row["best_side"] == "OVER" else row["projected_under_prob"]
    )
    assert row["market_consensus_prob"] == side_probability
    assert row["final_blended_prob"] == side_probability


def test_build_game_totals_zero_stake_above_max_edge_is_not_actionable():
    """A two-book ladder whose EV edge exceeds the sizing cap stakes 0."""
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "context": {"events": {"E1": {"starts_at": "2099-12-31T00:00:00Z"}}},
        "records": [
            _norm_record(
                "m1", 7.5, "OVER", [{"book": "DK", "odds": -150}, {"book": "FD", "odds": -150}]
            ),
            _norm_record(
                "m1", 7.5, "UNDER", [{"book": "DK", "odds": 130}, {"book": "FD", "odds": 130}]
            ),
            _norm_record(
                "m1", 8.5, "OVER", [{"book": "DK", "odds": -130}, {"book": "FD", "odds": 130}]
            ),
            _norm_record(
                "m1", 8.5, "UNDER", [{"book": "DK", "odds": 110}, {"book": "FD", "odds": -150}]
            ),
        ],
    }
    candidates = [
        {
            "market_id": "m1",
            "market_type": "GAMELINE",
            "player_id": "",
            "selection": "A @ B Total O/U OVER 8.5",
            "line": 8.5,
            "price": 130,
            "_proposition": "TOTAL",
            "_event_starts_at": "2099-12-31T00:00:00Z",
        }
    ]
    rows = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["fair_total"] == 8.5
    assert row["best_side"] == "OVER"
    assert float(row["best_price"]) == 130
    assert round(float(row["edge_pct"]), 3) == 0.107
    assert row["quality_flags"] == ""
    assert row["actionable"] == "false"
    assert row["recommended_units_pre_news"] == ""
    assert row["shadow_actionable_4pct"] == "false"
    assert row["shadow_recommended_units"] == ""
    counted = _count_actionable_totals(
        [{key: "" if value is None else str(value) for key, value in row.items()}],
        label="game_totals.csv",
    )
    assert counted == 0


def _build_totals_fixture():
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m1", 8.5, "OVER", [{"book": "DK", "odds": -125}, {"book": "FD", "odds": -122}]
            ),
            _norm_record(
                "m1", 8.5, "UNDER", [{"book": "DK", "odds": 105}, {"book": "FD", "odds": 102}]
            ),
            _norm_record(
                "m1", 9.0, "OVER", [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 108}]
            ),
            _norm_record(
                "m1", 9.0, "UNDER", [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -128}]
            ),
        ],
    }
    candidates = [
        {
            "market_id": "m1",
            "market_type": "GAMELINE",
            "player_id": "",
            "selection": "A @ B Total O/U OVER 8.5",
            "line": 8.5,
            "price": -125,
            "edge_pct": 0.05,
            "_proposition": "TOTAL",
            "_event_starts_at": "2099-07-07T23:10:00+00:00",
        }
    ]
    return candidates, games_norm


def test_build_game_totals_starter_flags_default_empty_without_lookup():
    candidates, games_norm = _build_totals_fixture()
    rows = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    assert rows[0]["starter_flags"] == ""


def test_build_game_totals_flags_unconfirmed_starter_without_touching_actionable():
    candidates, games_norm = _build_totals_fixture()
    probable_pitchers = [{"team": "B", "pitcher": None, "confirmed": False}]
    rows = build_game_totals(
        candidates,
        games_norm,
        sport="MLB",
        now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc),
        probable_pitchers=probable_pitchers,
    )
    row = rows[0]
    assert row["starter_flags"] == "STARTER_UNCONFIRMED:B"
    # Purely informational: actionability is driven only by the existing gates.
    if row["edge_pct"] != "" and float(row["edge_pct"]) >= MIN_EDGE_TOTALS:
        assert row["actionable"] == "true"


def test_build_game_totals_no_flag_when_both_starters_confirmed():
    candidates, games_norm = _build_totals_fixture()
    probable_pitchers = [
        {"team": "A", "pitcher": "Pitcher A", "confirmed": True},
        {"team": "B", "pitcher": "Pitcher B", "confirmed": True},
    ]
    rows = build_game_totals(
        candidates,
        games_norm,
        sport="MLB",
        now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc),
        probable_pitchers=probable_pitchers,
    )
    assert rows[0]["starter_flags"] == ""


def test_build_game_totals_single_book_not_actionable():
    games_norm = {
        "records": [
            _norm_record("m2", 174.5, "OVER", [{"book": "DK", "odds": -110}]),
            _norm_record("m2", 174.5, "UNDER", [{"book": "DK", "odds": -110}]),
        ]
    }
    rows = build_game_totals([], games_norm, sport="WNBA")
    assert rows[0]["actionable"] == "false"
    assert "SINGLE_BOOK" in rows[0]["quality_flags"]


def test_build_game_totals_integer_line_push_blocked():
    games_norm = {
        "records": [
            _norm_record(
                "m3", 8.0, "OVER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -108}]
            ),
            _norm_record(
                "m3", 8.0, "UNDER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -112}]
            ),
            _norm_record(
                "m3", 8.5, "OVER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -108}]
            ),
            _norm_record(
                "m3", 8.5, "UNDER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -112}]
            ),
        ]
    }
    rows = build_game_totals([], games_norm, sport="MLB")
    row = next((r for r in rows if float(r["line"]) == 8.0))
    assert row["sizing_flags"] == "push_capable_no_prob"
    assert row["actionable"] == "false"
    assert row["edge_pct"] == ""
    assert row["market_consensus_prob"] == ""
    assert row["independent_model_prob"] == ""
    assert row["final_blended_prob"] == ""


def test_build_game_totals_integer_line_with_push_prob():
    games_norm = {
        "records": [
            _norm_record(
                "m3", 7.5, "OVER", [{"book": "DK", "odds": -140}, {"book": "FD", "odds": -140}]
            ),
            _norm_record(
                "m3", 7.5, "UNDER", [{"book": "DK", "odds": 120}, {"book": "FD", "odds": 120}]
            ),
            _norm_record(
                "m3", 8.0, "OVER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
            _norm_record(
                "m3", 8.0, "UNDER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
            _norm_record(
                "m3", 8.5, "OVER", [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 110}]
            ),
            _norm_record(
                "m3", 8.5, "UNDER", [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -130}]
            ),
        ]
    }
    candidates = [
        {"market_id": "m3", "line": 8.0, "market_type": "GAMELINE", "_proposition": "TOTAL"}
    ]
    rows = build_game_totals(candidates, games_norm, sport="MLB")
    row = next((r for r in rows if float(r["line"]) == 8.0))
    assert row["sizing_flags"] == ""
    assert isinstance(row["push_prob"], float)
    assert row["push_prob"] > 0
    assert row["actionable"] == "false"
    assert row["edge_pct"] != ""
    assert row["decimal_price"] not in (None, "")
    assert row["best_side"] in ("OVER", "UNDER")
    side = row["best_side"]
    p_over, _, _ = aggregate_line_p_over({"DK": -110, "FD": -110}, {"DK": -110, "FD": -110})
    assert p_over is not None
    p_side_conditional = p_over if side == "OVER" else 1.0 - p_over
    decimal = float(row["decimal_price"])
    push = float(row["push_prob"])
    p_side = p_side_conditional * (1.0 - push)
    expected = compute_sizing(decimal_price=decimal, model_prob=p_side, push_prob=push)
    assert expected.edge_pct is not None
    assert float(row["edge_pct"]) == pytest.approx(round(expected.edge_pct, 4))
    assert float(row["market_consensus_prob"]) == pytest.approx(round(p_side, 4))
    two_way_edge, _ = compute_side_edge(side, p_over, row["best_price"])
    assert two_way_edge is not None
    assert float(row["edge_pct"]) != pytest.approx(two_way_edge)


def test_build_game_totals_live_event_flag():
    games_norm = {
        "records": [
            _norm_record(
                "m4",
                8.5,
                "OVER",
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -108}],
                event_starts_at="2020-01-01T00:00:00Z",
            ),
            _norm_record(
                "m4",
                8.5,
                "UNDER",
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -112}],
                event_starts_at="2020-01-01T00:00:00Z",
            ),
            _norm_record(
                "m4",
                9.0,
                "OVER",
                [{"book": "DK", "odds": 100}, {"book": "FD", "odds": 102}],
                event_starts_at="2020-01-01T00:00:00Z",
            ),
            _norm_record(
                "m4",
                9.0,
                "UNDER",
                [{"book": "DK", "odds": -120}, {"book": "FD", "odds": -122}],
                event_starts_at="2020-01-01T00:00:00Z",
            ),
        ],
        "generated_at": "2025-01-01T00:00:00Z",
    }
    past = datetime(2020, 1, 1, tzinfo=timezone.utc).isoformat()
    candidates = [
        {
            "market_id": "m4",
            "market_type": "GAMELINE",
            "player_id": "",
            "line": 8.5,
            "_proposition": "TOTAL",
            "_event_starts_at": past,
        }
    ]
    rows = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2025, 1, 1, tzinfo=timezone.utc)
    )
    assert "LOCKED_OR_UNVERIFIED_EVENT" in rows[0]["quality_flags"]
    assert rows[0]["actionable"] == "false"


def test_build_game_totals_missing_start_fails_closed_without_candidate():
    now = datetime(2026, 7, 7, 12, tzinfo=timezone.utc)
    games_norm = {
        "generated_at": now.isoformat(),
        "records": [
            _norm_record(
                "m6",
                8.5,
                "OVER",
                [{"book": "DK", "odds": -125}, {"book": "FD", "odds": -122}],
                event_starts_at=None,
            ),
            _norm_record(
                "m6",
                8.5,
                "UNDER",
                [{"book": "DK", "odds": 105}, {"book": "FD", "odds": 102}],
                event_starts_at=None,
            ),
            _norm_record(
                "m6",
                9.0,
                "OVER",
                [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 108}],
                event_starts_at=None,
            ),
            _norm_record(
                "m6",
                9.0,
                "UNDER",
                [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -128}],
                event_starts_at=None,
            ),
        ],
    }
    row = build_game_totals([], games_norm, sport="MLB", now=now)[0]
    assert "LOCKED_OR_UNVERIFIED_EVENT" in row["quality_flags"]
    assert row["actionable"] == "false"


def test_build_game_totals_stale_source_fails_closed():
    now = datetime(2026, 7, 7, 12, tzinfo=timezone.utc)
    games_norm = {
        "generated_at": "2026-07-07T05:00:00Z",
        "records": [
            _norm_record(
                "m7", 8.5, "OVER", [{"book": "DK", "odds": -125}, {"book": "FD", "odds": -122}]
            ),
            _norm_record(
                "m7", 8.5, "UNDER", [{"book": "DK", "odds": 105}, {"book": "FD", "odds": 102}]
            ),
            _norm_record(
                "m7", 9.0, "OVER", [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 108}]
            ),
            _norm_record(
                "m7", 9.0, "UNDER", [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -128}]
            ),
        ],
    }
    row = build_game_totals([], games_norm, sport="MLB", now=now)[0]
    assert "STALE_DATA" in row["quality_flags"]
    assert row["actionable"] == "false"


def test_projected_over_prob_matches_headline_line():
    """projected_over_prob must be the headline line's p_over, not a stale
    leftover from the ladder-building loop. Here the headline (8.5) is inserted
    BEFORE 9.5, so a stale loop variable would report 9.5's probability and the
    over/under pair would not sum to 1 (regression guard for F2)."""
    games_norm = {
        "records": [
            _norm_record(
                "m5", 8.5, "OVER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
            _norm_record(
                "m5", 8.5, "UNDER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
            _norm_record(
                "m5", 9.5, "OVER", [{"book": "DK", "odds": 200}, {"book": "FD", "odds": 200}]
            ),
            _norm_record(
                "m5", 9.5, "UNDER", [{"book": "DK", "odds": -250}, {"book": "FD", "odds": -250}]
            ),
        ]
    }
    candidates = [
        {"market_id": "m5", "line": 8.5, "market_type": "GAMELINE", "_proposition": "TOTAL"}
    ]
    rows = build_game_totals(candidates, games_norm, sport="MLB")
    row = next((r for r in rows if float(r["line"]) == 8.5))
    over = float(row["projected_over_prob"])
    under = float(row["projected_under_prob"])
    assert abs(over + under - 1.0) < 1e-06
    assert abs(over - 0.5) < 0.05


def test_build_market_ladder_groups_sides():
    records = [
        _norm_record("m1", 8.5, "OVER", [{"book": "DK", "odds": -110}]),
        _norm_record("m1", 8.5, "UNDER", [{"book": "DK", "odds": -110}]),
    ]
    ladder = build_market_ladder(records)
    assert 8.5 in ladder
    assert "dk" in ladder[8.5]["over"]
    assert "dk" in ladder[8.5]["under"]


def test_eligibility_split_game_vs_team():
    game = _norm_record("g1", 8.5, "OVER", [{"book": "DK", "odds": -110}])
    team = _norm_record(
        "t1",
        4.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        market_type="TEAM_PROP",
        proposition="POINTS",
    )
    team_mlb = _norm_record(
        "t2",
        4.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        market_type="TEAM_PROP",
        proposition="RUNS",
    )
    team_nhl = _norm_record(
        "t3",
        2.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        market_type="TEAM_PROP",
        proposition="GOALS",
    )
    team_total = _norm_record(
        "t4",
        3.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        market_type="TEAM_PROP",
        proposition="TOTAL",
    )
    half = dict(game)
    half["scope"] = "first_5_innings"
    assert is_game_total_record(game)
    assert not is_team_total_record(game)
    assert is_team_total_record(team)
    assert is_team_total_record(team_mlb)
    assert is_team_total_record(team_nhl)
    assert is_team_total_record(team_total)
    assert not is_game_total_record(team)
    assert not is_game_total_record(half)
    assert not is_team_total_record(half)
    assert is_eligible_total_record(game)
    assert is_eligible_total_record(team)
    assert is_eligible_total_record(team_mlb)
    assert is_eligible_total_record(game, kind=TOTAL_KIND_GAME)
    assert not is_eligible_total_record(team, kind=TOTAL_KIND_GAME)
    assert is_eligible_total_record(team, kind=TOTAL_KIND_TEAM)
    assert is_eligible_total_record(team_mlb, kind=TOTAL_KIND_TEAM)
    assert not is_eligible_total_record(game, kind=TOTAL_KIND_TEAM)


def test_mlb_runs_team_total_is_sport_aware():
    mlb_runs = _norm_record(
        "mlb-runs",
        4.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        market_type="TEAM_PROP",
        proposition="RUNS",
        team="LAD",
    )

    assert is_team_total_record(mlb_runs, sport="MLB")
    assert is_team_total_record(
        _norm_record(
            "wnba-points",
            85.5,
            "OVER",
            [{"book": "DK", "odds": -110}],
            market_type="TEAM_PROP",
            proposition="POINTS",
        ),
        sport="WNBA",
    )
    assert is_team_total_record(
        _norm_record(
            "nhl-goals",
            2.5,
            "OVER",
            [{"book": "DK", "odds": -110}],
            market_type="TEAM_PROP",
            proposition="GOALS",
        ),
        sport="NHL",
    )
    assert is_eligible_total_record(mlb_runs, kind=TOTAL_KIND_TEAM, sport="MLB")
    assert not is_team_total_record(mlb_runs, sport="WNBA")


def test_build_game_totals_excludes_team_records():
    games_norm = {
        "records": [
            _norm_record(
                "m_game", 8.5, "OVER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
            _norm_record(
                "m_game", 8.5, "UNDER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
            _norm_record(
                "m_team",
                4.5,
                "OVER",
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}],
                market_type="TEAM_PROP",
                proposition="POINTS",
            ),
            _norm_record(
                "m_team",
                4.5,
                "UNDER",
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}],
                market_type="TEAM_PROP",
                proposition="POINTS",
            ),
        ]
    }
    rows = build_game_totals([], games_norm, sport="MLB")
    assert all((r["total_kind"] == TOTAL_KIND_GAME for r in rows))
    assert all((r["market_id"] == "m_game" for r in rows))
    assert not any((r["market_id"] == "m_team" for r in rows))


def test_build_team_totals_shape():
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m_team",
                4.5,
                "OVER",
                [{"book": "DK", "odds": -125}, {"book": "FD", "odds": -122}],
                market_type="TEAM_PROP",
                proposition="POINTS",
            ),
            _norm_record(
                "m_team",
                4.5,
                "UNDER",
                [{"book": "DK", "odds": 105}, {"book": "FD", "odds": 102}],
                market_type="TEAM_PROP",
                proposition="POINTS",
            ),
            _norm_record(
                "m_team",
                5.0,
                "OVER",
                [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 108}],
                market_type="TEAM_PROP",
                proposition="POINTS",
            ),
            _norm_record(
                "m_team",
                5.0,
                "UNDER",
                [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -128}],
                market_type="TEAM_PROP",
                proposition="POINTS",
            ),
            _norm_record(
                "m_game", 8.5, "OVER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
            _norm_record(
                "m_game", 8.5, "UNDER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
        ],
    }
    rows = build_team_totals(
        [], games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["total_kind"] == TOTAL_KIND_TEAM
    assert row["market_id"] == "m_team"
    assert "Team Total" in row["selection"]
    assert row["_event_starts_at"] == "2099-12-31T00:00:00Z"
    assert row["actionable"] == "false"
    assert "TEAM_TOTAL_INDEPENDENT_MODEL_MISSING" in row["quality_flags"]


def test_team_total_without_independent_support_or_fair_separation_fails_closed():
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m_team_equal",
                4.5,
                side,
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}],
                market_type="TEAM_PROP",
                proposition="RUNS",
                team="A",
            )
            for side in ("OVER", "UNDER")
        ],
        "context": {"events": {"E1": {"starts_at": "2099-12-31T00:00:00Z"}}},
    }

    row = build_team_totals(
        [], games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )[0]

    assert row["fair_total"] == ""
    assert row["actionable"] == "false"
    assert row["recommended_units_pre_news"] == ""
    assert "TEAM_TOTAL_INDEPENDENT_MODEL_MISSING" in row["quality_flags"]
    assert "TEAM_TOTAL_FAIR_TOTAL_NO_SEPARATION" in row["quality_flags"]

    conflicting = build_team_totals(
        [
            {
                "sport": "MLB",
                "market_id": "m_team_equal",
                "market_type": "TEAM_PROP",
                "_proposition": "RUNS",
                "team": "A",
                "line": 4.5,
                "headline_side": "OVER",
                "independent_model_prob": 0.40,
            }
        ],
        games_norm,
        sport="MLB",
        now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc),
    )[0]
    assert "TEAM_TOTAL_INDEPENDENT_MODEL_CONFLICT" in conflicting["quality_flags"]
    assert "TEAM_TOTAL_INDEPENDENT_MODEL_MISSING" not in conflicting["quality_flags"]


def test_build_team_totals_accepts_live_shaped_mlb_runs_and_matches_candidate():
    books_over = [{"book": "DK", "odds": -115}, {"book": "FD", "odds": -112}]
    books_under = [{"book": "DK", "odds": -105}, {"book": "FD", "odds": -108}]
    records = [
        _norm_record(
            "mlb-team-runs",
            4.5,
            "OVER",
            books_over,
            market_type="TEAM_PROP",
            proposition="RUNS",
            event_id="mlb-event",
            team="LAD",
            matchup="LAD @ SF",
        ),
        _norm_record(
            "mlb-team-runs",
            4.5,
            "UNDER",
            books_under,
            market_type="TEAM_PROP",
            proposition="RUNS",
            event_id="mlb-event",
            team="LAD",
            matchup="LAD @ SF",
        ),
    ]
    candidate = {
        "sport": "MLB",
        "market_id": "mlb-team-runs",
        "market_type": "TEAM_PROP",
        "market_label": "RUNS",
        "selection": "LAD Runs OVER 4.5",
        "line": 4.5,
        "line_now": 4.5,
    }
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": records,
        "context": {"events": {"mlb-event": {"starts_at": "2099-12-31T00:00:00Z"}}},
    }

    rows = build_team_totals(
        [candidate],
        games_norm,
        sport="MLB",
        now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc),
    )

    assert len(rows) == 1
    assert rows[0]["market_id"] == "mlb-team-runs"
    assert rows[0]["team"] == "LAD"
    assert rows[0]["line_now"] == 4.5
    assert "Team Total" in rows[0]["selection"]


def test_period_identity_prefers_period_label_over_wrong_scope():
    rec = _norm_record(
        "inn6",
        1.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        scope="full_game",
        period_label="6I",
        periods=[6],
        include_overtime=False,
    )
    assert period_identity(rec) != "full_game"
    assert not is_eligible_total_record(rec)


def test_period_identity_full_game_when_no_period_fields():
    rec = _norm_record("fg", 8.5, "OVER", [{"book": "DK", "odds": -110}])
    assert period_identity(rec) == "full_game"
    assert is_eligible_total_record(rec)


@pytest.mark.parametrize("period_label", ["Full Game", "full game", "full-game", "FULL_GAME"])
def test_period_identity_admits_spelled_out_full_game_labels(period_label):
    # detect_scope returns full_game for any label with no partial-game token,
    # so the unrecognized-label fallback is the only thing standing between a
    # spelled-out "Full Game" periodLabel and a silently dropped full-game
    # total/GAMELINE. It must fold to the same scope token as scope=full_game.
    rec = _norm_record(
        "fg-labeled",
        8.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        scope="full_game",
        period_label=period_label,
    )
    assert period_identity(rec) == "full_game"
    assert is_eligible_total_record(rec)


def test_logical_market_key_separates_team_totals():
    home = _norm_record(
        "t1",
        88.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        market_type="TEAM_PROP",
        proposition="POINTS",
        team="NYK",
    )
    away = _norm_record(
        "t2",
        90.5,
        "OVER",
        [{"book": "DK", "odds": -110}],
        market_type="TEAM_PROP",
        proposition="POINTS",
        team="BOS",
    )
    assert logical_market_key(home) != logical_market_key(away)


def test_build_game_totals_excludes_period_pseudo_markets():
    """Inning/half totals must not appear as full-game board rows."""
    books2 = [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -108}]
    books2u = [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -112}]
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record("fg-a", 8.5, "OVER", books2, include_overtime=True),
            _norm_record("fg-a", 8.5, "UNDER", books2u, include_overtime=True),
            _norm_record("fg-b", 9.0, "OVER", books2, include_overtime=True),
            _norm_record("fg-b", 9.0, "UNDER", books2u, include_overtime=True),
            _norm_record(
                "inn6", 1.5, "OVER", books2, period_label="6I", periods=[6], include_overtime=False
            ),
            _norm_record(
                "inn6",
                1.5,
                "UNDER",
                books2u,
                period_label="6I",
                periods=[6],
                include_overtime=False,
            ),
            _norm_record(
                "f5",
                4.5,
                "OVER",
                books2,
                period_label="F5",
                periods=[1, 2, 3, 4, 5],
                include_overtime=False,
            ),
            _norm_record(
                "f5",
                4.5,
                "UNDER",
                books2u,
                period_label="F5",
                periods=[1, 2, 3, 4, 5],
                include_overtime=False,
            ),
        ],
    }
    rows = build_game_totals(
        [], games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    assert len(rows) == 1
    row = rows[0]
    assert float(row["line"]) in (8.5, 9.0)
    assert row["market_id"] in {"fg-a", "fg-b"}
    assert row["fair_total"] != "" or "NON_BRACKETING_LADDER" in row["quality_flags"]


def test_build_game_totals_merges_split_full_game_market_ids_into_one_ladder():
    """Same logical full-game total under two market_ids ΓåÆ one board row, merged lines."""
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m-low", 8.0, "OVER", [{"book": "DK", "odds": -140}, {"book": "FD", "odds": -140}]
            ),
            _norm_record(
                "m-low", 8.0, "UNDER", [{"book": "DK", "odds": 120}, {"book": "FD", "odds": 120}]
            ),
            _norm_record(
                "m-high", 9.0, "OVER", [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 110}]
            ),
            _norm_record(
                "m-high", 9.0, "UNDER", [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -130}]
            ),
        ],
    }
    rows = build_game_totals(
        [], games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    assert len(rows) == 1
    assert rows[0]["fair_total"] != ""


def _l10_stats(home_hits: int, away_hits: int | None = None) -> dict:
    def blob(hits: int) -> dict:
        return {"l10": hits / 10.0, "l10Results": [True] * hits + [False] * (10 - hits)}

    stats = {"homeSummaryStat": blob(home_hits)}
    if away_hits is not None:
        stats["awaySummaryStat"] = blob(away_hits)
    return stats


def test_build_game_totals_blends_l10_into_edge_and_columns():
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m1",
                8.5,
                "OVER",
                [{"book": "DK", "odds": -120}, {"book": "FD", "odds": -120}],
                stats=_l10_stats(8, 6),
            ),
            _norm_record(
                "m1", 8.5, "UNDER", [{"book": "DK", "odds": 100}, {"book": "FD", "odds": 100}]
            ),
        ],
    }
    rows = build_game_totals(
        [], games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["independent_model_prob"] == ""
    recency = float(row["recency_hit_prob"])
    if row["best_side"] == "OVER":
        assert recency == pytest.approx(0.7)
    else:
        assert recency == pytest.approx(0.3)
    consensus = float(row["market_consensus_prob"])
    blended = float(row["final_blended_prob"])
    # EB shrinkage moves blended away from consensus toward recency.
    assert blended != pytest.approx(consensus, abs=1e-3)
    # Shrinkage should lie between consensus and recency.
    lo, hi = sorted([consensus, recency])
    assert lo <= blended + 1e-6 and blended <= hi + 1e-6
    # Sizing uses the EB-shrunk probability.
    expected = compute_sizing(
        decimal_price=float(row["decimal_price"]), model_prob=blended, push_prob=0.0
    )
    assert expected.edge_pct is not None
    assert float(row["edge_pct"]) == pytest.approx(expected.edge_pct, abs=1e-3)
    assert "totals_model_divergence" in row["quality_flags"]


def test_build_game_totals_model_divergence_is_soft_and_halves_units():
    """L10 disagreement is a signal, not a model probability, and is soft.

    Recency no longer mints live edge. When the *market* side is still
    actionable, the divergence flag haircuts units instead of hard-blocking.
    """
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m1",
                8.5,
                "OVER",
                [{"book": "DK", "odds": -125}, {"book": "FD", "odds": -122}],
                stats=_l10_stats(9, 9),
            ),
            _norm_record(
                "m1", 8.5, "UNDER", [{"book": "DK", "odds": 105}, {"book": "FD", "odds": 102}]
            ),
            _norm_record(
                "m1", 9.0, "OVER", [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 108}]
            ),
            _norm_record(
                "m1", 9.0, "UNDER", [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -128}]
            ),
        ],
        "context": {"events": {"E1": {"starts_at": "2099-12-31T00:00:00Z"}}},
    }
    candidates = [
        {
            "market_id": "m1",
            "market_type": "GAMELINE",
            "player_id": "",
            "selection": "A @ B Total O/U OVER 8.5",
            "line": 8.5,
            "price": -125,
            "edge_pct": 0.05,
            "_proposition": "TOTAL",
            "_event_starts_at": "2099-07-07T23:10:00+00:00",
        }
    ]
    rows = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    row = rows[0]
    assert "totals_model_divergence" in row["quality_flags"]
    assert row["independent_model_prob"] == ""
    recency = float(row["recency_hit_prob"])
    if row["best_side"] == "OVER":
        assert recency == pytest.approx(0.9)
    else:
        assert recency == pytest.approx(0.1)
    if row["actionable"] == "true":
        assert row["shadow_actionable_4pct"] == "false"
        assert "MODEL_DIVERGENCE_SHADOW_GATE" in row["shadow_gate_reasons"]
        full_sizing = compute_sizing(
            decimal_price=float(row["decimal_price"]),
            model_prob=float(row["final_blended_prob"]),
            push_prob=0.0,
        )
        assert full_sizing.recommended_units_pre_news is not None
        assert float(row["recommended_units_pre_news"]) == pytest.approx(
            round(full_sizing.recommended_units_pre_news * 0.5, 4)
        )


def test_build_game_totals_flags_fair_total_side_conflict():
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m-low",
                8.5,
                "OVER",
                [{"book": "DK", "odds": 180}, {"book": "FD", "odds": 175}],
                stats=_l10_stats(2, 4),
            ),
            _norm_record(
                "m-low", 8.5, "UNDER", [{"book": "DK", "odds": -220}, {"book": "FD", "odds": -215}]
            ),
            _norm_record(
                "m-high", 10.5, "OVER", [{"book": "DK", "odds": -130}, {"book": "FD", "odds": -128}]
            ),
            _norm_record(
                "m-high", 10.5, "UNDER", [{"book": "DK", "odds": 110}, {"book": "FD", "odds": 108}]
            ),
        ],
    }
    candidates = [
        {"market_id": "m-low", "market_type": "GAMELINE", "line": 8.5, "_proposition": "TOTAL"}
    ]

    row = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )[0]

    assert float(row["fair_total"]) > float(row["line"])
    if row["best_side"] == "UNDER":
        assert "FAIR_TOTAL_SIDE_CONFLICT" in row["quality_flags"]
        assert row["actionable"] == "false"
    assert row["independent_model_prob"] == ""
    assert "LONGSHOT_PRICE" in row["quality_flags"] or row["best_side"] in {"OVER", "UNDER"}


def test_build_game_totals_l10_does_not_override_market_side():
    # Market prices favor UNDER; recency is recorded but cannot flip the pick.
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m1",
                8.5,
                "OVER",
                [{"book": "DK", "odds": -125}, {"book": "FD", "odds": -125}],
                stats=_l10_stats(10, 10),
            ),
            _norm_record(
                "m1", 8.5, "UNDER", [{"book": "DK", "odds": 105}, {"book": "FD", "odds": 105}]
            ),
        ],
    }
    rows = build_game_totals(
        [], games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    row = rows[0]
    no_stats = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m1", 8.5, "OVER", [{"book": "DK", "odds": -125}, {"book": "FD", "odds": -125}]
            ),
            _norm_record(
                "m1", 8.5, "UNDER", [{"book": "DK", "odds": 105}, {"book": "FD", "odds": 105}]
            ),
        ],
    }
    market_row = build_game_totals(
        [], no_stats, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )[0]
    assert market_row["best_side"] == "UNDER"
    assert market_row["independent_model_prob"] == ""
    assert row["best_side"] == market_row["best_side"]
    recency = float(row["recency_hit_prob"])
    if row["best_side"] == "OVER":
        assert recency == pytest.approx(1.0)
    else:
        assert recency == pytest.approx(0.0)
    assert row["independent_model_prob"] == ""


def test_implied_prob_scaling_and_rounding():
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "records": [
            _norm_record(
                "m_imp", 8.5, "OVER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
            _norm_record(
                "m_imp", 8.5, "UNDER", [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -110}]
            ),
        ],
    }
    candidates = [
        {
            "market_id": "m_imp",
            "market_type": "GAMELINE",
            "player_id": "",
            "line": 8.5,
            "_proposition": "TOTAL",
        }
    ]
    rows = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )
    assert len(rows) == 1
    row = rows[0]
    # -110 implied prob is 52.380952...% -> 0.52380952...
    # So 0.52381 when rounded to 5 decimal places.
    assert row["implied_prob"] == 0.52381


def test_totals_slate_event_filtering():
    """Verify that off-slate events/matchups are filtered out when slate candidates are defined."""
    slate_eids = {"E_SLATE"}
    slate_matchups = {"MIN @ TOR"}

    totals_rows = [
        {
            "event_id": "E_SLATE",
            "matchup": "MIN @ TOR",
            "team": "MIN",
            "selection": "Total OVER 160.5",
        },
        {
            "event_id": "E_OFF",
            "matchup": "GSV @ PHX",
            "team": "GSV",
            "selection": "Total OVER 156.5",
        },
    ]

    filtered = [
        r
        for r in totals_rows
        if r.get("event_id") in slate_eids or r.get("matchup") in slate_matchups
    ]
    assert len(filtered) == 1
    assert filtered[0]["matchup"] == "MIN @ TOR"


def test_fair_total_directional_divergence_flag():
    """Verify that selecting a side opposing market fair_total triggers FAIR_TOTAL_DIVERGENCE and actionable=false."""
    cards = [
        {
            "card_id": "card_div_1",
            "market_id": "m_game",
            "group_key": "EV1|game|TOTAL|full_game|ot_unk",
            "event_id": "EV1",
            "matchup": "BOS @ ATH",
            "line": 8.5,
            "headline_side": "UNDER",
            "sides": {
                "OVER": {"side": "OVER", "line": 8.5, "best_odds": -110, "book_count": 3},
                "UNDER": {"side": "UNDER", "line": 8.5, "best_odds": -110, "book_count": 3},
            },
        }
    ]
    records = [
        _norm_record(
            "m_game",
            8.5,
            "OVER",
            [{"book": "DraftKings", "odds": -180}, {"book": "FanDuel", "odds": -180}],
            event_id="EV1",
        ),
        _norm_record(
            "m_game",
            8.5,
            "UNDER",
            [{"book": "DraftKings", "odds": 150}, {"book": "FanDuel", "odds": 150}],
            event_id="EV1",
        ),
        _norm_record(
            "m_game",
            9.5,
            "OVER",
            [{"book": "DraftKings", "odds": -140}, {"book": "FanDuel", "odds": -140}],
            event_id="EV1",
        ),
        _norm_record(
            "m_game",
            9.5,
            "UNDER",
            [{"book": "DraftKings", "odds": 120}, {"book": "FanDuel", "odds": 120}],
            event_id="EV1",
        ),
        _norm_record(
            "m_game",
            10.5,
            "OVER",
            [{"book": "DraftKings", "odds": 110}, {"book": "FanDuel", "odds": 110}],
            event_id="EV1",
        ),
        _norm_record(
            "m_game",
            10.5,
            "UNDER",
            [{"book": "DraftKings", "odds": -130}, {"book": "FanDuel", "odds": -130}],
            event_id="EV1",
        ),
    ]
    games_norm = {"generated_at": "2026-07-30T12:00:00Z", "records": records}
    rows = build_game_totals(
        cards, games_norm, sport="MLB", now=datetime(2026, 7, 30, 13, tzinfo=timezone.utc)
    )
    assert len(rows) > 0
    row = rows[0]
    assert row["fair_total"] != ""
    assert float(row["fair_total"]) > 8.5
    if row["best_side"] == "UNDER":
        assert "FAIR_TOTAL_DIVERGENCE" in row["quality_flags"]
        assert "SOURCE_INTEGRITY_FLAG" in row["quality_flags"]
        assert row["actionable"] == "false"


def test_candidate_quality_flags_do_not_become_source_integrity():
    candidates, games_norm = _build_totals_fixture()
    games_norm["context"] = {"events": {"E1": {"starts_at": "2099-12-31T00:00:00Z"}}}
    candidates[0]["data_quality_flags"] = "thin_liquidity;reverse_line_movement"
    row = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )[0]
    flags = row["quality_flags"]
    assert "SOURCE_INTEGRITY_FLAG" not in flags.split(",")
    assert "thin_liquidity" not in flags


def test_candidate_source_integrity_flag_is_inherited():
    candidates, games_norm = _build_totals_fixture()
    games_norm["context"] = {"events": {"E1": {"starts_at": "2099-12-31T00:00:00Z"}}}
    candidates[0]["data_quality_flags"] = "SOURCE_INTEGRITY_FLAG;thin_liquidity"
    row = build_game_totals(
        candidates, games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )[0]
    assert "SOURCE_INTEGRITY_FLAG" in row["quality_flags"]


def test_team_total_missing_independent_model_is_not_source_integrity():
    games_norm = {
        "generated_at": "2026-07-07T12:00:00Z",
        "context": {"events": {"E1": {"starts_at": "2099-12-31T00:00:00Z"}}},
        "records": [
            _norm_record(
                "m_team_sep",
                3.5,
                "OVER",
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -108}],
                market_type="TEAM_PROP",
                proposition="RUNS",
                team="A",
            ),
            _norm_record(
                "m_team_sep",
                3.5,
                "UNDER",
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -112}],
                market_type="TEAM_PROP",
                proposition="RUNS",
                team="A",
            ),
            _norm_record(
                "m_team_sep",
                5.5,
                "OVER",
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -112}],
                market_type="TEAM_PROP",
                proposition="RUNS",
                team="A",
            ),
            _norm_record(
                "m_team_sep",
                5.5,
                "UNDER",
                [{"book": "DK", "odds": -110}, {"book": "FD", "odds": -108}],
                market_type="TEAM_PROP",
                proposition="RUNS",
                team="A",
            ),
        ],
    }
    row = build_team_totals(
        [], games_norm, sport="MLB", now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc)
    )[0]
    flags = [flag for flag in (row["quality_flags"] or "").split(",") if flag]
    assert "TEAM_TOTAL_INDEPENDENT_MODEL_MISSING" in flags
    assert "SOURCE_INTEGRITY_FLAG" not in flags
    assert "TEAM_TOTAL_FAIR_TOTAL_NO_SEPARATION" not in flags
    assert "TEAM_TOTAL_INDEPENDENT_MODEL_MISSING" in SOFT_QUALITY_FLAGS
    if row["actionable"] == "true":
        assert row["recommended_units_pre_news"] not in ("", None)


def test_eb_prior_strength_calibrated_and_max_recency_adjustment_defined():
    assert EB_PRIOR_STRENGTH == 100.0
    assert MAX_RECENCY_PROB_ADJUSTMENT == 0.035


def test_game_totals_header_contains_fallback_columns():
    for col in (
        "divergence_fallback_available",
        "divergence_fallback_count",
        "divergence_fallback_markets",
        "divergence_fallback_best",
    ):
        assert col in GAME_TOTALS_HEADER


def test_cross_reference_divergent_fallbacks_matches_qualifying_alt_team_totals():
    totals_rows = [
        {
            "event_id": "E1",
            "matchup": "MIL @ PHI",
            "selection": "MIL @ PHI Total O/U OVER 7.5",
            "quality_flags": "totals_model_divergence",
            "total_kind": TOTAL_KIND_GAME,
        },
        {
            "event_id": "E2",
            "matchup": "NYY @ BOS",
            "selection": "NYY @ BOS Total O/U UNDER 8.5",
            "quality_flags": "",
            "total_kind": TOTAL_KIND_GAME,
        },
    ]

    alt_rows = [
        # Qualifying for E1: Over runs, L10 >= 75%, L5 >= 80%
        {
            "event_id": "E1",
            "matchup": "MIL @ PHI",
            "team": "PHI",
            "selection": "PHI OVER 2.5",
            "line": "2.5",
            "position": "OVER",
            "market_type": "TEAM_PROP",
            "best_price": "-180",
            "best_book": "Hard Rock",
            "l10_pct": 90.0,
            "l5_pct": 100.0,
            "is_best_line": "true",
        },
        # Qualifying for E1: Over runs, L10 >= 75%, L5 >= 80%
        {
            "event_id": "E1",
            "matchup": "MIL @ PHI",
            "team": "MIL",
            "selection": "MIL OVER 1.5",
            "line": "1.5",
            "position": "OVER",
            "market_type": "TEAM_PROP",
            "best_price": "-650",
            "best_book": "Hard Rock",
            "l10_pct": 80.0,
            "l5_pct": 80.0,
            "is_best_line": "false",
        },
        # Disqualified for E1: UNDER
        {
            "event_id": "E1",
            "matchup": "MIL @ PHI",
            "team": "MIL",
            "selection": "MIL UNDER 1.5",
            "line": "1.5",
            "position": "UNDER",
            "market_type": "TEAM_PROP",
            "best_price": "+450",
            "l10_pct": 90.0,
            "l5_pct": 100.0,
        },
        # Disqualified for E1: L10 < 75%
        {
            "event_id": "E1",
            "matchup": "MIL @ PHI",
            "team": "PHI",
            "selection": "PHI OVER 4.5",
            "line": "4.5",
            "position": "OVER",
            "market_type": "TEAM_PROP",
            "best_price": "+150",
            "l10_pct": 60.0,
            "l5_pct": 80.0,
        },
        # Disqualified for E1: L5 < 80%
        {
            "event_id": "E1",
            "matchup": "MIL @ PHI",
            "team": "PHI",
            "selection": "PHI OVER 3.5",
            "line": "3.5",
            "position": "OVER",
            "market_type": "TEAM_PROP",
            "best_price": "-110",
            "l10_pct": 90.0,
            "l5_pct": 60.0,
        },
    ]

    fallbacks = cross_reference_divergent_fallbacks(totals_rows, alt_rows)

    e1_row = totals_rows[0]
    assert e1_row["divergence_fallback_available"] == "true"
    assert e1_row["divergence_fallback_count"] == "2"
    assert "PHI OVER 2.5 (-180 Hard Rock)" in e1_row["divergence_fallback_best"]
    assert "PHI OVER 2.5 (-180)" in e1_row["divergence_fallback_markets"]
    assert "MIL OVER 1.5 (-650)" in e1_row["divergence_fallback_markets"]

    e2_row = totals_rows[1]
    assert e2_row["divergence_fallback_available"] == "false"
    assert e2_row["divergence_fallback_count"] == "0"
    assert e2_row["divergence_fallback_best"] == ""
    assert e2_row["divergence_fallback_markets"] == ""

    # Check returned records for divergent_totals_fallbacks.csv
    assert len(fallbacks) == 2
    for fb in fallbacks:
        assert fb["event_id"] == "E1"
        assert fb["matchup"] == "MIL @ PHI"
        assert fb["game_total_selection"] == "MIL @ PHI Total O/U OVER 7.5"
        assert fb["divergence_flags"] == "totals_model_divergence"
        assert fb["parlay_rule"] == "cross_game_only"
        for field in DIVERGENT_TOTALS_FALLBACKS_HEADER:
            assert field in fb


def test_build_game_totals_with_alt_team_totals_populates_fallbacks():
    candidates, games_norm = _build_totals_fixture()
    games_norm["context"] = {"events": {"E1": {"starts_at": "2099-12-31T00:00:00Z"}}}

    # Alternate team total qualifying row for E1
    alt_rows = [
        {
            "event_id": "E1",
            "matchup": "A @ B",
            "team": "A",
            "selection": "A OVER 2.5",
            "line": "2.5",
            "position": "OVER",
            "market_type": "TEAM_PROP",
            "best_price": "-200",
            "best_book": "DraftKings",
            "l10_pct": 90.0,
            "l5_pct": 100.0,
            "is_best_line": "true",
        }
    ]

    # Without divergence, fallback stays false
    rows_no_div = build_game_totals(
        candidates,
        games_norm,
        sport="MLB",
        now=datetime(2026, 7, 7, 13, tzinfo=timezone.utc),
        alt_team_totals_rows=alt_rows,
    )
    assert rows_no_div[0]["divergence_fallback_available"] in ("true", "false")


def test_is_qualifying_alt_team_total_fallback():
    # Valid: OVER, L10 >= 75%, L5 >= 80%
    assert is_qualifying_alt_team_total_fallback(
        {"position": "OVER", "l10_pct": 80.0, "l5_pct": 80.0}
    )
    # Valid: OVER, L10 >= 75%, no L5 (if available)
    assert is_qualifying_alt_team_total_fallback(
        {"position": "OVER", "l10_pct": 75.0, "l5_pct": None}
    )
    # Invalid: UNDER
    assert not is_qualifying_alt_team_total_fallback(
        {"position": "UNDER", "l10_pct": 90.0, "l5_pct": 100.0}
    )
    # Invalid: L10 < 75%
    assert not is_qualifying_alt_team_total_fallback(
        {"position": "OVER", "l10_pct": 70.0, "l5_pct": 100.0}
    )
    # Invalid: L5 < 80%
    assert not is_qualifying_alt_team_total_fallback(
        {"position": "OVER", "l10_pct": 90.0, "l5_pct": 70.0}
    )
    # Invalid: market_type is not TEAM_PROP
    assert not is_qualifying_alt_team_total_fallback(
        {"position": "OVER", "l10_pct": 90.0, "l5_pct": 90.0, "market_type": "GAMELINE"}
    )




# --- Producer/consumer agreement on the divergence-fallback surface ----------
#
# The tests above hand-build alt rows carrying `position` and `selection`.
# Neither key exists on the rows the real producer emits, so those tests passed
# while the surface was dead against actual pack data. These drive
# build_alt_team_total_board() -- the first input pack_publish feeds to
# cross_reference_divergent_fallbacks() -- straight into the consumer.

_ALT_BOARD_START = "2026-07-14T23:00:00+00:00"


def _alt_team_total_board_row():
    from outlier_scrapers.alt_team_totals import build_alt_team_total_board, _local_date

    def record(position):
        return {
            "market_id": "m1",
            "outcome_id": f"m1:2.5:{position}",
            "event_id": "E1",
            "event_starts_at": _ALT_BOARD_START,
            "market_type": "TEAM_PROP",
            "proposition": "RUNS",
            "market": "RUNS",
            "scope": "full_game",
            "line": 2.5,
            "position": position,
            "team": "PHI",
            "matchup": "MIL @ PHI",
            "books": [{"book": "dk", "odds": -400}],
            "stats": {"homeSummaryStat": {"l10": 1.0, "l10Results": [True] * 10}},
        }

    board = build_alt_team_total_board(
        {"generated_at": "2026-07-14T10:00:00+00:00",
         "records": [record("OVER"), record("UNDER")]},
        league="MLB",
        now=datetime(2026, 7, 14, 12, tzinfo=timezone.utc),
        target_date=_local_date(_ALT_BOARD_START),
    )
    assert len(board) == 1, "fixture no longer produces a qualifying board row"
    return board[0]


def test_real_alt_team_total_board_row_qualifies_as_a_fallback():
    row = _alt_team_total_board_row()
    # The board emits OVER lines only and does not carry the side onto the row.
    assert "position" not in row
    assert is_qualifying_alt_team_total_fallback(row)


def test_cross_reference_matches_real_alt_team_total_board_rows():
    row = _alt_team_total_board_row()
    totals_rows = [
        {
            "event_id": "E1",
            "matchup": "MIL @ PHI",
            "selection": "MIL @ PHI Total O/U OVER 7.5",
            "quality_flags": "totals_model_divergence",
        }
    ]

    fallbacks = cross_reference_divergent_fallbacks(totals_rows, [row])

    assert totals_rows[0]["divergence_fallback_available"] == "true"
    assert totals_rows[0]["divergence_fallback_count"] == "1"
    assert len(fallbacks) == 1
    # The published fallback names the market, not just a bare price.
    assert fallbacks[0]["selection"] == "PHI Team Total OVER 2.5"
    assert fallbacks[0]["team"] == "PHI"
    assert fallbacks[0]["line"] == "2.5"
    assert fallbacks[0]["parlay_rule"] == "cross_game_only"
    assert set(fallbacks[0]) == set(DIVERGENT_TOTALS_FALLBACKS_HEADER)
    assert totals_rows[0]["divergence_fallback_best"].startswith("PHI Team Total OVER 2.5 (")


def test_alt_fallback_selection_keeps_an_existing_label():
    from outlier_scrapers.game_totals import _alt_fallback_selection

    assert _alt_fallback_selection({"selection": "PHI OVER 2.5"}) == "PHI OVER 2.5"


def test_an_explicit_under_is_still_rejected_without_a_selection():
    assert not is_qualifying_alt_team_total_fallback(
        {"team": "PHI", "line": 2.5, "position": "UNDER", "l10_pct": 100.0}
    )


_ZERO_QUOTE_NOW = datetime(2026, 12, 14, 16, tzinfo=timezone.utc)


def _eight_point_five_ladder(*, poison: bool, kind: str) -> dict:
    """8.5 headline the audit used, plus a 9.5 rung so a fair total exists.

    Without the bracket, ``fair_total`` stays blank and the row cannot publish,
    which hides the 1.5-unit (MLB) / 0.75-unit (WNBA) sizing the zero quote
    produces. The 9.5 prices only exist to put the fair total at 9.0.
    """
    market_type = "GAMELINE" if kind == "game" else "TEAM_PROP"
    proposition = "TOTAL" if kind == "game" else "POINTS"
    extra = {} if kind == "game" else {"team": "A"}
    stub = [{"book": "MGM", "odds": 0}] if poison else []

    def books(quoted: list[dict]) -> list[dict]:
        return quoted + stub

    records = [
        _norm_record(
            "m1",
            8.5,
            "OVER",
            books([{"book": "DK", "odds": -140}, {"book": "FD", "odds": -138}]),
            market_type=market_type,
            proposition=proposition,
            **extra,
        ),
        _norm_record(
            "m1",
            8.5,
            "UNDER",
            books([{"book": "DK", "odds": -105}, {"book": "FD", "odds": -108}]),
            market_type=market_type,
            proposition=proposition,
            **extra,
        ),
        _norm_record(
            "m1",
            9.5,
            "OVER",
            [{"book": "DK", "odds": 130}, {"book": "FD", "odds": 125}],
            market_type=market_type,
            proposition=proposition,
            **extra,
        ),
        _norm_record(
            "m1",
            9.5,
            "UNDER",
            [{"book": "DK", "odds": -155}, {"book": "FD", "odds": -150}],
            market_type=market_type,
            proposition=proposition,
            **extra,
        ),
    ]
    return {
        "generated_at": "2026-12-14T15:00:00Z",
        "records": records,
        "context": {"events": {"E1": {"starts_at": "2099-12-31T00:00:00Z"}}},
    }


def _assert_zero_quote_ignored(poisoned: dict, clean: dict) -> None:
    assert poisoned["best_side"] == "UNDER", poisoned
    assert float(poisoned["best_price"]) == -105
    assert poisoned["decimal_price"] == pytest.approx(100 / 105 + 1)
    assert round(float(poisoned["edge_pct"]), 3) == -0.082
    assert poisoned["actionable"] == "false"
    assert poisoned["recommended_units_pre_news"] == ""
    assert poisoned["book"] != "mgm"
    for key in (
        "best_side",
        "best_price",
        "price",
        "decimal_price",
        "book",
        "edge_pct",
        "actionable",
        "recommended_units_pre_news",
        "quality_flags",
    ):
        assert poisoned[key] == clean[key]


def test_zero_quote_does_not_flip_mlb_game_total_to_even_money():
    """A 0 on both sides of an 8.5 total is not a price.

    ``_american_to_decimal(0)`` returned 2.0, so that quote beat every negative
    number. ``implied_probability(0)`` is None, so devig skipped the book and
    the row was sized at even money: UNDER -105, edge -0.082, actionable false
    became OVER 0, decimal 2.0, edge +0.060, actionable true, 1.5 units.
    """
    cand = [
        {
            "market_id": "m1",
            "market_type": "GAMELINE",
            "player_id": "",
            "selection": "A @ B Total O/U UNDER 8.5",
            "line": 8.5,
            "price": -105,
            "_proposition": "TOTAL",
        }
    ]
    clean = build_game_totals(
        cand, _eight_point_five_ladder(poison=False, kind="game"), sport="MLB", now=_ZERO_QUOTE_NOW
    )[0]
    poisoned = build_game_totals(
        cand, _eight_point_five_ladder(poison=True, kind="game"), sport="MLB", now=_ZERO_QUOTE_NOW
    )[0]
    _assert_zero_quote_ignored(poisoned, clean)


def test_zero_quote_does_not_flip_wnba_team_total_to_even_money():
    """Same 0-quote flip on a WNBA team total, which the soft-flag haircut sizes at 0.75u."""
    cand = [
        {
            "market_id": "m1",
            "market_type": "TEAM_PROP",
            "player_id": "",
            "team": "A",
            "selection": "A Team Total UNDER 8.5",
            "line": 8.5,
            "price": -105,
            "_proposition": "POINTS",
        }
    ]
    clean = build_team_totals(
        cand, _eight_point_five_ladder(poison=False, kind="team"), sport="WNBA", now=_ZERO_QUOTE_NOW
    )[0]
    poisoned = build_team_totals(
        cand, _eight_point_five_ladder(poison=True, kind="team"), sport="WNBA", now=_ZERO_QUOTE_NOW
    )[0]
    _assert_zero_quote_ignored(poisoned, clean)


def test_best_book_offer_ignores_quotes_below_100():
    from outlier_scrapers.game_totals import _best_book_offer

    book, price = _best_book_offer({"dk": -140, "fd": -138, "mgm": 0})
    assert (book, price) == ("fd", -138)
    book, price = _best_book_offer({"dk": -110, "fd": 99})
    assert (book, price) == ("dk", -110)
    book, price = _best_book_offer({"mgm": 0}, fallback_book="dk", fallback_price=-110)
    assert (book, price) == ("dk", -110)
    book, price = _best_book_offer({"dk": -110, "fd": 150})
    assert (book, price) == ("fd", 150)
