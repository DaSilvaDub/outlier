"""Traced NFL best bets: six pillars, verdict gating, snapshots, audit, weekly dates."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from outlier_nfl.best_bets import (
    CONTRADICTS,
    ESTIMATED,
    MISSING,
    PILLARS,
    PROVISIONAL,
    REJECTED,
    STALE,
    UPGRADE_B_GATES,
    VALIDATED,
    VERIFIED,
    TraceInputs,
    _best_book,
    _f,
    _price,
    american_to_decimal,
    build_best_bets,
    merge_payloads,
    render_best_bets_markdown,
)
from outlier_nfl.pipeline import NflPipeline, load_injury_report
from outlier_nfl.snapshots import (
    append_snapshot,
    load_snapshots,
    movement_index,
    prop_key,
    snapshot_path,
    week_start,
)
from outlier_nfl.weekly import remaining_week_dates

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "nfl"

GAME_DAY = "2026-10-04"
KICKOFF = "2026-10-04T17:00:00Z"  # 1:00 PM ET Sunday


def _prop(position: str = "OVER", odds: int = -110, implied: float = 52.381, **kw):
    row = {
        "event_id": "E1",
        "event_starts_at": KICKOFF,
        "matchup": "DAL @ PHI",
        "team": "PHI",
        "opponent": "DAL",
        "player_name": "A.J. Brown",
        "player_id": "p1",
        "market": "REC",
        "market_raw": "Receptions",
        "position": position,
        "line": 5.5,
        "books": [{"book": "DraftKings", "odds": odds, "odds_raw": str(odds)}],
        "best_odds": odds,
        "implied_probability": implied,
        "l5_hit_rate": 0.8,
        "l10_hit_rate": 0.8,
        "l20_hit_rate": None,
        "season_hit_rate": 0.75,
        "scope": "full_game",
        "is_consensus_line": True,
        "confidence_tier": "TIER_2_STRONG",
        "calibration_tags": [],
    }
    row.update(kw)
    return row


def _external():
    records = []
    for week, targets in ((1, 9), (2, 10), (3, 8)):
        records.append({"source": "ngs", "kind": "receiving", "week": week, "player": "A.J. Brown",
                        "team": "PHI", "targets": targets, "avg_separation": 3.4})
        for name, sep in (("Other WR", 2.6), ("Third WR", 2.9), ("Fourth WR", 3.0)):
            records.append({"source": "ngs", "kind": "receiving", "week": week, "player": name,
                            "team": "NYG", "targets": 5, "avg_separation": sep})
    # DAL leaks pass EPA; other teams spread around zero.
    for team, epa in (("DAL", 0.25), ("NYG", 0.0), ("SF", -0.1), ("KC", -0.05), ("PHI", 0.02)):
        for week in (1, 2, 3):
            records.append({"source": "pbp", "kind": "team_defense", "team": team, "week": week,
                            "plays": 60, "pass_epa_per_play": epa, "rush_epa_per_play": 0.0,
                            "epa_per_play": epa / 2})
    records.append({"source": "schedule", "week": 5, "home_team": "PHI", "away_team": "DAL"})
    return records


def _movement(open_line=5.5, last_line=5.5, snapshots=2, open_implied=50.0, last_implied=52.4):
    from outlier_nfl.snapshots import prop_key

    return {
        prop_key(_prop()): {
            "snapshots": snapshots, "open_taken_at": "2026-09-29T14:00:00Z", "open_line": open_line,
            "open_odds": -100, "open_implied": open_implied, "last_taken_at": "2026-10-04T14:30:00Z",
            "last_line": last_line, "last_odds": -110, "last_implied": last_implied,
        }
    }


def _inputs(props=None, run_date=GAME_DAY, movement=None, inactive=None, **kw):
    base = dict(
        props=props if props is not None else [_prop(), _prop("UNDER", odds=-110, implied=52.381)],
        run_date=run_date,
        scripts=[{"event_id": "E1", "home_team": "PHI", "away_team": "DAL", "prop_signals": []}],
        external_metrics=_external(),
        usage_players=[{"player": "A.J. Brown", "team": "PHI", "games": 3, "target_share": 0.27,
                        "carry_share": 0.0, "targets_pg": 9.0, "carries_pg": 0.0}],
        weather=[{"event_id": "E1", "venue": "outdoor", "wind_mph": 6.0, "pass_adjustment": 0.0,
                  "tags": [], "forecast_status": "ok", "venue_source": "schedule",
                  "hours_in_window": 4}],
        inactive_by_team={"PHI": [], "DAL": ["Trevon Diggs"]} if inactive is None else inactive,
        tapes={"DAL": {"pass_rush": 58.0, "pressure_rate": 0.31}},
        movement=_movement() if movement is None else movement,
    )
    base.update(kw)
    return TraceInputs(**base)


def _pick(payload, position="OVER"):
    return next(p for p in payload["picks"] if p["position"] == position)


def test_card_with_provisional_rows_reports_no_bet():
    payload = build_best_bets(_inputs(run_date="2026-10-02"))
    assert payload["counts"][PROVISIONAL] > 0

    report = render_best_bets_markdown(payload, title="NFL card")

    assert "**NO BET** | Total stake 0.00% of bankroll" in report
    sections = report.split("## Provisional research (zero stake)")
    assert "## Validated card\n\nNo validated picks." in sections[0]
    assert "A.J. Brown" not in sections[0]
    assert "| 0.00% |" in sections[1]


def test_card_totals_all_validated_stakes_even_when_display_is_limited():
    payload = build_best_bets(_inputs())
    approved = _pick(payload)
    assert approved["verdict"] == VALIDATED
    approved["stake_fraction"] = 0.003
    research = {**approved, "verdict": PROVISIONAL, "player_name": "Research player"}
    approved_second = {**approved, "rank": 2, "player_name": "Second validated player"}
    payload["picks"] = [research, approved, approved_second]
    payload["counts"] = {VALIDATED: 2, PROVISIONAL: 1, REJECTED: 0}

    report = render_best_bets_markdown(payload, title="NFL card", limit=1)

    assert "**BET** | Total stake 0.60% of bankroll" in report
    assert "| 0.30% |" in report
    assert "Second validated player" not in report
    assert "Research player" not in report

    approved["stake_fraction"] = approved_second["stake_fraction"] = 0.0
    report = render_best_bets_markdown(payload, title="NFL card")
    assert "**NO BET** | Total stake 0.00% of bankroll" in report
    validated_section, research_section = report.split("## Provisional research (zero stake)")
    assert "Second validated player" in validated_section
    assert "Research player" not in validated_section
    assert "| 0.00% |" in research_section.split("## Candidate traces")[0]

    approved["stake_fraction"] = 0.00001
    report = render_best_bets_markdown(payload, title="NFL card")
    assert "**BET** | Total stake <0.01% of bankroll" in report
    assert "| <0.01% |" in report


def test_fully_traced_pick_validates_on_game_day():
    payload = build_best_bets(_inputs())
    pick = _pick(payload)
    statuses = {name: pick["pillars"][name]["status"] for name in PILLARS}
    assert statuses == {name: VERIFIED for name in PILLARS}, statuses
    assert pick["verdict"] == VALIDATED
    assert pick["rank"] == 1
    assert pick["edge"] > 0 and pick["stake_fraction"] > 0
    # Every external input reached the pick and is in its evidence.
    assert pick["pillars"]["opportunity"]["evidence"]["ngs_volume_weeks"] == 3
    assert pick["pillars"]["opportunity"]["evidence"]["usage_target_share"] == 0.27
    assert pick["pillars"]["matchup"]["evidence"]["opp_epa_z"] > 0
    assert pick["pillars"]["matchup"]["evidence"]["ngs_avg_separation"] == 3.4
    assert pick["pillars"]["matchup"]["evidence"]["separation_delta"] > 0  # applied, not just shown
    assert pick["pillars"]["injury_weather"]["evidence"]["opponent_inactive"] == ["Trevon Diggs"]
    assert pick["pillars"]["price"]["evidence"]["devig"] == "two_sided"
    assert pick["final_p"] > pick["base_p"]  # leaky DAL pass D + market moving toward OVER
    steps = [t["step"] for t in pick["trace"]]
    assert steps[0] == "base" and steps[-1] == "final_p"
    audit = payload["audit"]
    assert audit["external_sources"]["ngs"]["consumed_keys"] == 3
    assert audit["external_sources"]["pbp"]["consumed_keys"] == 1
    assert audit["usage_profiles"]["consumed"] == 1


def test_early_week_run_is_stale_and_provisional():
    pick = _pick(build_best_bets(_inputs(run_date="2026-09-29")))
    assert pick["pillars"]["injury_weather"]["status"] == STALE
    assert pick["verdict"] == PROVISIONAL
    assert pick["stake_fraction"] == 0.0
    assert "injury_weather:STALE" in pick["gaps"]


def test_single_snapshot_leaves_market_missing():
    pick = _pick(build_best_bets(_inputs(movement=_movement(snapshots=1))))
    assert pick["pillars"]["market"]["status"] == MISSING
    assert pick["verdict"] == PROVISIONAL


def test_market_moving_against_side_rejects():
    pick = _pick(build_best_bets(_inputs(movement=_movement(open_line=72.5, last_line=69.5))))
    assert pick["pillars"]["market"]["status"] == CONTRADICTS
    assert pick["verdict"] == REJECTED


def test_inactive_player_rejected():
    pick = _pick(build_best_bets(_inputs(inactive={"PHI": ["A.J. Brown"], "DAL": []})))
    assert pick["pillars"]["injury_weather"]["status"] == CONTRADICTS
    assert pick["verdict"] == REJECTED


def test_missing_injury_report_is_not_treated_as_clean():
    pick = _pick(build_best_bets(_inputs(inactive_by_team=None)))
    assert pick["pillars"]["injury_weather"]["status"] == MISSING
    assert pick["verdict"] == PROVISIONAL


def test_no_edge_at_price_rejects():
    props = [_prop(odds=-400, implied=80.0), _prop("UNDER", odds=300, implied=25.0)]
    pick = _pick(build_best_bets(_inputs(props=props)))
    assert pick["pillars"]["price"]["status"] == CONTRADICTS
    assert pick["verdict"] == REJECTED


@pytest.mark.parametrize("odds,stored", [(10000, 0.99), (9900, 1.0)])
def test_longshot_percent_implied_devigs_below_one_percent(odds, stored):
    """+9900/+10000 store 1.0/0.99 percent. Reading those as fractions validates -110."""
    from outlier_nfl.games import american_to_implied_probability

    assert american_to_implied_probability(odds) == stored
    over = _prop(odds=-110, implied=american_to_implied_probability(-110))
    under = _prop("UNDER", odds=odds, implied=stored)
    pick = _pick(build_best_bets(_inputs(props=[over, under])))
    evidence = pick["pillars"]["price"]["evidence"]
    assert evidence["devig"] == "two_sided"
    assert evidence["opposite_implied"] == pytest.approx(stored / 100.0)
    assert pick["pillars"]["price"]["status"] == CONTRADICTS
    assert "no edge at the best available price" in pick["pillars"]["price"]["notes"]
    assert pick["verdict"] == REJECTED
    assert pick["stake_fraction"] == 0.0
    assert pick["edge"] < 0


def _by_line(*rows):
    return {prop_key(row) + (_f(row.get("line")),): row for row in rows}


def test_pickem_book_does_not_outprice_the_regulated_book():
    """Underdog -110 must not outrank DraftKings -250 on the validating slate.

    Sleeper, Dabble and the display name "Underdog Fantasy" are the same hole:
    the card was taking the pick'em price.
    """
    under = _prop("UNDER", odds=-110, implied=52.381)
    for book in ("Underdog", "Sleeper", "Dabble", "Underdog Fantasy"):
        over = _prop(
            odds=-110,
            books=[
                {"book": book, "odds": -110, "odds_raw": "-110"},
                {"book": "DraftKings", "odds": -250, "odds_raw": "-250"},
            ],
        )
        pillar = _price(over, 0.62, _by_line(over, under))
        evidence = pillar.evidence
        assert evidence["best_odds"] == -250, book
        assert evidence["decimal"] == 1.4
        assert evidence["implied"] == 0.7143
        assert evidence["devig"] == "two_sided"
        assert evidence["fair_p"] == 0.5769
        assert evidence["edge"] == 0.0431
        assert evidence["ev_per_unit"] == -0.132
        assert evidence["stake_if_validated"] == 0.0
        assert pillar.status == CONTRADICTS
        assert _best_book(over) == "DraftKings"

        pick = _pick(build_best_bets(_inputs(props=[over, under])))
        assert pick["best_book"] == "DraftKings", book
        assert pick["best_odds"] == -250
        assert pick["edge"] == -0.0021
        assert pick["ev_per_unit"] == -0.1952
        assert pick["pillars"]["price"]["status"] == CONTRADICTS
        assert pick["verdict"] == REJECTED
        assert pick["stake_fraction"] == 0.0


def test_underdog_fantasy_only_board_stays_under_the_dfs_cap():
    """'Underdog Fantasy' is the same pick'em book as exact 'Underdog'.

    The exact name is already PROVISIONAL. The display name must not validate
    at stake 0.02 with no DFS note. The 0.02 cap itself stays put.
    """
    def board(book: str):
        over = _prop(odds=-110, books=[{"book": book, "odds": -110, "odds_raw": "-110"}])
        under = _prop(
            "UNDER", odds=-110, books=[{"book": book, "odds": -110, "odds_raw": "-110"}],
        )
        return _pick(build_best_bets(_inputs(props=[over, under])))

    alias = board("Underdog Fantasy")
    exact = board("Underdog")
    assert alias["verdict"] == PROVISIONAL
    assert alias["stake_fraction"] == 0.0
    assert alias["best_book"] == "Underdog Fantasy"
    assert alias["best_odds"] == -110
    assert alias["pillars"]["price"]["status"] == ESTIMATED
    assert alias["pillars"]["price"]["evidence"]["stake_if_validated"] == 0.02
    assert any("DFS pick'em" in note for note in alias["pillars"]["price"]["notes"])
    assert exact["verdict"] == PROVISIONAL
    assert exact["stake_fraction"] == 0.0
    assert exact["pillars"]["price"]["status"] == ESTIMATED
    assert any("DFS pick'em" in note for note in exact["pillars"]["price"]["notes"])


def test_mixed_board_prices_stakes_and_grades_at_the_regulated_book():
    """PrizePicks -137 must not outrank DraftKings -250. Model 0.62, under -110."""
    over = _prop(
        odds=-137,
        implied=57.806,
        books=[
            {"book": "PrizePicks", "odds": -137, "odds_raw": "-137"},
            {"book": "DraftKings", "odds": -250, "odds_raw": "-250"},
        ],
    )
    under = _prop("UNDER", odds=-110, implied=52.381)
    pillar = _price(over, 0.62, _by_line(over, under))
    evidence = pillar.evidence
    assert evidence["best_odds"] == -250
    assert evidence["decimal"] == 1.4
    assert evidence["implied"] == 0.7143
    assert evidence["devig"] == "two_sided"
    assert evidence["fair_p"] == 0.5769
    assert evidence["edge"] == 0.0431
    assert evidence["ev_per_unit"] == -0.132
    assert evidence["stake_if_validated"] == 0.0
    assert pillar.status == CONTRADICTS
    assert "no positive expected return at the quoted price" in pillar.notes
    assert _best_book(over) == "DraftKings"

    pick = _pick(build_best_bets(_inputs(props=[over, under])))
    assert pick["best_odds"] == -250
    assert pick["best_book"] == "DraftKings"
    assert pick["pillars"]["price"]["status"] == CONTRADICTS
    assert pick["pillars"]["price"]["evidence"]["stake_if_validated"] == 0.0
    assert pick["edge"] == pick["pillars"]["price"]["evidence"]["edge"]
    assert pick["ev_per_unit"] == pick["pillars"]["price"]["evidence"]["ev_per_unit"]
    assert pick["verdict"] == REJECTED
    assert pick["stake_fraction"] == 0.0


def test_two_sided_devig_reads_both_sides_at_the_regulated_book():
    """Our side off DraftKings and the other side off PrizePicks is not a devig.

    PrizePicks tops both sides of this board. Taking the sportsbook price on the
    priced side and the pick'em price on the other leaves the two implieds
    summing to 1.000 -- a zero-vig two-way market, which no book quotes -- and
    hands back our own implied as the fair price.
    """
    over = _prop(
        odds=-110,
        implied=52.381,
        books=[
            {"book": "PrizePicks", "odds": -110, "odds_raw": "-110"},
            {"book": "DraftKings", "odds": -120, "odds_raw": "-120"},
        ],
    )
    under = _prop(
        "UNDER",
        odds=120,
        implied=45.4545,
        books=[
            {"book": "PrizePicks", "odds": 120, "odds_raw": "120"},
            {"book": "DraftKings", "odds": 100, "odds_raw": "100"},
        ],
    )
    pillar = _price(over, 0.62, _by_line(over, under))
    evidence = pillar.evidence
    assert evidence["best_odds"] == -120  # DraftKings, not the PrizePicks -110
    assert evidence["implied"] == 0.5455
    # DraftKings +100 on the other side, not the PrizePicks +120 (0.4545).
    assert evidence["opposite_implied"] == 0.5
    assert evidence["devig"] == "two_sided"
    assert evidence["fair_p"] == 0.5217
    assert evidence["edge"] == 0.0983


def test_prizepicks_only_board_stays_estimated_under_the_dfs_cap():
    """No regulated quote: keep the PrizePicks price and the pick'em cap."""
    over = _prop(
        odds=-137,
        implied=57.806,
        books=[{"book": "PrizePicks", "odds": -137, "odds_raw": "-137"}],
    )
    under = _prop("UNDER", odds=-110, implied=52.381)
    pillar = _price(over, 0.62, _by_line(over, under))
    assert pillar.evidence["devig"] == "two_sided"
    assert pillar.evidence["best_odds"] == -137
    assert pillar.evidence["edge"] == 0.0954
    assert pillar.evidence["stake_if_validated"] == 0.02
    assert pillar.status == ESTIMATED
    assert any("DFS pick'em" in note for note in pillar.notes)
    assert _best_book(over) == "PrizePicks"


def test_underdog_best_price_never_passes_as_a_regulated_quote():
    """Underdog -115 beating DraftKings -140 must not price or label the pick.

    ``sportsbook_best_american`` only drops PrizePicks, so a mixed board whose
    best American price sat at a pick'em book graded VERIFIED off a flat payout:
    no DFS cap, edge and stake computed at -115, ``best_book`` "Underdog".
    """
    over = _prop(
        odds=-115,
        implied=53.488,
        books=[
            {"book": "Underdog", "odds": -115, "odds_raw": "-115"},
            {"book": "DraftKings", "odds": -140, "odds_raw": "-140"},
        ],
    )
    under = _prop("UNDER", odds=-110, implied=52.381)
    pillar = _price(over, 0.62, _by_line(over, under))
    assert pillar.evidence["best_odds"] == -140
    assert pillar.evidence["devig"] == "two_sided"
    assert pillar.evidence["implied"] == 0.5833
    assert _best_book(over) == "DraftKings"

    pick = _pick(build_best_bets(_inputs(props=[over, under])))
    assert pick["best_odds"] == -140
    assert pick["best_book"] == "DraftKings"
    assert pick["pillars"]["price"]["evidence"]["best_odds"] == -140
    assert not any("DFS pick'em" in note for note in pick["pillars"]["price"]["notes"])


def test_a_spaced_pickem_book_name_still_earns_the_dfs_cap():
    """A "Prize Picks" quote is PrizePicks: compare compact keys, not raw names."""
    over = _prop(
        odds=-137,
        implied=57.806,
        books=[{"book": "Prize Picks", "odds": -137, "odds_raw": "-137"}],
    )
    under = _prop("UNDER", odds=-110, implied=52.381)
    pillar = _price(over, 0.62, _by_line(over, under))
    assert pillar.evidence["best_odds"] == -137
    assert pillar.status == ESTIMATED
    assert any("DFS pick'em" in note for note in pillar.notes)
    assert _best_book(over) == "Prize Picks"


def test_a_regulated_book_with_no_usable_odds_still_earns_the_dfs_cap():
    """DraftKings quoted but priceless: the pick'em fallback must stay capped."""
    over = _prop(
        odds=-115,
        implied=53.488,
        books=[
            {"book": "Underdog", "odds": -115, "odds_raw": "-115"},
            {"book": "DraftKings", "odds": None, "odds_raw": ""},
        ],
    )
    under = _prop("UNDER", odds=-110, implied=52.381)
    pillar = _price(over, 0.62, _by_line(over, under))
    assert pillar.evidence["best_odds"] == -115
    assert pillar.status == ESTIMATED
    assert any("DFS pick'em" in note for note in pillar.notes)
    assert _best_book(over) == "Underdog"


def test_underdog_multiplier_never_becomes_the_priced_quote():
    """``sportsbook_best_american`` excludes PrizePicks only.

    A board quoting DraftKings, Underdog and PrizePicks must still be priced
    and staked at the DraftKings quote; the Underdog multiplier is the highest
    American number on it but is not a regulated price.
    """
    over = _prop(
        odds=105,
        implied=48.78,
        books=[
            {"book": "DraftKings", "odds": -115, "odds_raw": "-115"},
            {"book": "Underdog", "odds": 105, "odds_raw": "+105"},
            {"book": "PrizePicks", "odds": -100, "odds_raw": "-100"},
        ],
    )
    under = _prop("UNDER", odds=-115, implied=53.488)
    pillar = _price(over, 0.60, _by_line(over, under))
    assert pillar.evidence["best_odds"] == -115
    assert _best_book(over) == "DraftKings"
    # Priced off a regulated quote, so the pick'em cap does not apply.
    assert not any("DFS pick'em" in note for note in pillar.notes)


def test_pickem_price_is_capped_even_when_a_regulated_book_is_quoted():
    """The cap follows the quote that was used, not the board's book mix.

    A regulated book with no parseable price leaves the pick'em multiplier
    driving edge, EV and stake; that still has to carry the cap.
    """
    over = _prop(
        odds=-100,
        implied=50.0,
        books=[
            {"book": "DraftKings", "odds": None, "odds_raw": None},
            {"book": "PrizePicks", "odds": -100, "odds_raw": "-100"},
        ],
    )
    under = _prop("UNDER", odds=-110, implied=52.381)
    pillar = _price(over, 0.62, _by_line(over, under))
    assert pillar.evidence["best_odds"] == -100
    assert pillar.status == ESTIMATED
    assert any("DFS pick'em" in note for note in pillar.notes)


def test_one_sided_price_is_estimated_not_verified():
    pick = _pick(build_best_bets(_inputs(props=[_prop()])))
    assert pick["pillars"]["price"]["status"] == ESTIMATED
    assert pick["pillars"]["price"]["evidence"]["devig"] == "assumed_-110_overround"
    assert pick["verdict"] == PROVISIONAL


def test_zero_price_is_even_money_and_never_sinks_the_card():
    """A feed quoting 0 must not divide by zero and lose every other pick."""
    assert american_to_decimal(0) == 2.0
    props = [
        _prop(odds=0, implied=50.0, books=[{"book": "FanDuel", "odds": 0, "odds_raw": "0"}]),
        _prop("UNDER", odds=-110, implied=52.381),
        _prop(player_name="DeVonta Smith", player_id="p2", line=55.5),
    ]
    payload = build_best_bets(_inputs(props=props))
    assert len(payload["picks"]) == 3  # the junk price costs no other candidate
    zero = _pick(payload)
    assert zero["pillars"]["price"]["evidence"]["decimal"] == 2.0


def test_weather_signal_flows_once_and_misnamed_market_is_orphaned():
    scripts = [{
        "event_id": "E1", "home_team": "PHI", "away_team": "DAL",
        "prop_signals": [
            {"event_id": "E1", "player_name": "A.J. Brown", "team": "PHI", "market": "REC_YDS",
             "side": "UNDER", "tag": "WEATHER_WIND_HIGH", "reason": "wind", "confidence": "HIGH",
             "volume_adjustment": -0.10},
            {"event_id": "E1", "player_name": "Jalen Hurts", "team": "PHI",
             "market": "LONGEST_PASSING_COMPLETION", "side": "UNDER", "tag": "WEATHER_WIND_HIGH",
             "reason": "wind", "confidence": "HIGH", "volume_adjustment": -0.10},
        ],
    }]
    props = [_prop(market="REC_YDS", line=70.5), _prop("UNDER", market="REC_YDS", line=70.5)]
    payload = build_best_bets(_inputs(props=props, scripts=scripts))
    over = _pick(payload)
    weather = over["pillars"]["injury_weather"]
    assert [s["tag"] for s in weather["evidence"]["signals"]] == ["WEATHER_WIND_HIGH"]
    assert weather["delta"] == pytest.approx(-0.025)
    assert weather["status"] == CONTRADICTS
    under = _pick(payload, "UNDER")
    assert under["pillars"]["injury_weather"]["delta"] == pytest.approx(0.025)
    orphans = payload["audit"]["signals"]["orphaned"]
    assert [(o["market"], o["reason"]) for o in orphans] == [
        ("LONGEST_PASSING_COMPLETION", "no_prop_offered")
    ]
    assert "ORPHAN WEATHER_WIND_HIGH Jalen Hurts" in render_best_bets_markdown(payload, title="t")


def test_orphan_audit_flags_market_name_mismatch_for_priced_player():
    hurts = _prop(player_name="Jalen Hurts", market="LONG_PASS", line=38.5)
    scripts = [{
        "event_id": "E1", "home_team": "PHI", "away_team": "DAL",
        "prop_signals": [
            {"event_id": "E1", "player_name": "Jalen Hurts", "team": "PHI",
             "market": "LONGEST_PASSING_COMPLETION", "side": "UNDER", "tag": "WEATHER_WIND",
             "reason": "wind", "confidence": "MEDIUM", "volume_adjustment": -0.06},
        ],
    }]
    payload = build_best_bets(_inputs(props=[_prop(), hurts], scripts=scripts))
    (orphan,) = payload["audit"]["signals"]["orphaned"]
    assert orphan["reason"] == "market_not_joined"
    assert orphan["player_markets"] == ["LONG_PASS"]
    assert "[market_not_joined]" in render_best_bets_markdown(payload, title="t")


def test_regression_signal_counts_in_historical_pillar_only():
    scripts = [{
        "event_id": "E1", "home_team": "PHI", "away_team": "DAL",
        "prop_signals": [
            {"event_id": "E1", "player_name": "A.J. Brown", "team": "PHI", "market": "REC_YDS",
             "side": "UNDER", "tag": "EFFICIENCY_HOT", "reason": "hot", "confidence": "MEDIUM",
             "volume_adjustment": -0.10},
            {"event_id": "E1", "player_name": "A.J. Brown", "team": "PHI", "market": "REC_YDS",
             "side": "OVER", "tag": "MATCHUP_COVERAGE_LEAK", "reason": "leak", "confidence": "HIGH",
             "volume_adjustment": 0.15},
        ],
    }]
    props = [_prop(market="REC_YDS", line=70.5), _prop("UNDER", market="REC_YDS", line=70.5)]
    over = _pick(build_best_bets(_inputs(props=props, scripts=scripts)))
    assert over["pillars"]["historical"]["evidence"]["overridden_signals"] == [
        "OVERRIDDEN_MATCHUP_COVERAGE_LEAK"
    ]
    assert "signals" not in over["pillars"]["matchup"]["evidence"]
    assert over["pillars"]["historical"]["status"] == CONTRADICTS


def test_total_adjustment_is_capped():
    big = [{"event_id": "E1", "player_name": "A.J. Brown", "team": "PHI", "market": "REC_YDS",
            "side": "OVER", "tag": tag, "reason": "x", "confidence": "HIGH", "volume_adjustment": 0.5}
           for tag in ("VACATED_TARGETS", "MATCHUP_COVERAGE_LEAK")]
    scripts = [{"event_id": "E1", "home_team": "PHI", "away_team": "DAL", "prop_signals": big}]
    over = _pick(build_best_bets(_inputs(scripts=scripts)))
    for name in PILLARS[:-1]:
        assert abs(over["pillars"][name]["delta"]) <= 0.03 + 1e-9
    assert over["final_p"] - over["base_p"] <= 0.08 + 1e-9


def test_merge_payloads_reranks_across_dates():
    a = build_best_bets(_inputs())
    b = build_best_bets(_inputs(run_date="2026-09-29"))
    merged = merge_payloads([b, a], run_date=GAME_DAY)
    assert merged["picks"][0]["verdict"] == VALIDATED
    assert [p["rank"] for p in merged["picks"]] == list(range(1, len(merged["picks"]) + 1))
    assert merged["settings"] == a["settings"]
    b["settings"] = {**b["settings"], "pillar_cap": 0.05}
    with pytest.raises(ValueError):
        merge_payloads([a, b], run_date=GAME_DAY)


def test_epa_is_weighted_by_pass_plays_not_all_plays():
    from outlier_nfl.best_bets import _Sources

    rows = [
        {"source": "pbp", "kind": "team_defense", "team": "DAL", "week": 1, "plays": 60,
         "pass_rate": 0.9, "pass_epa_per_play": 0.4, "rush_epa_per_play": 0.0, "epa_per_play": 0.1},
        {"source": "pbp", "kind": "team_defense", "team": "DAL", "week": 2, "plays": 60,
         "pass_rate": 0.1, "pass_epa_per_play": -0.4, "rush_epa_per_play": 0.0, "epa_per_play": 0.1},
    ]
    src = _Sources(TraceInputs(props=[], run_date=GAME_DAY, external_metrics=rows))
    # 54 pass plays at +0.4 and 6 at -0.4: (54*0.4 - 6*0.4) / 60 = 0.32 (all-plays weighting gives 0.0)
    assert src.defense["DAL"]["pass_epa_per_play"] == pytest.approx(0.32)


def test_ngs_audit_checks_the_markets_own_kind():
    ext = [r for r in _external() if not (r.get("source") == "ngs" and r.get("player") == "A.J. Brown")]
    ext.append({"source": "ngs", "kind": "rushing", "week": 1, "player": "A.J. Brown", "team": "PHI",
                "rush_attempts": 1})
    payload = build_best_bets(_inputs(external_metrics=ext, usage_players=[]))
    assert payload["audit"]["candidates_without_ngs"] == ["A.J. Brown"]
    assert _pick(payload)["pillars"]["opportunity"]["status"] == MISSING


# --- snapshots --------------------------------------------------------------


@pytest.mark.parametrize(
    "day, start",
    [("2026-09-29", "2026-09-29"), ("2026-10-01", "2026-09-29"), ("2026-10-04", "2026-09-29"),
     ("2026-10-05", "2026-09-29"), ("2026-10-06", "2026-10-06")],
)
def test_week_starts_on_tuesday(day, start):
    assert week_start(day).isoformat() == start


def test_snapshots_track_first_seen_vs_latest(tmp_path):
    append_snapshot(tmp_path, GAME_DAY, [_prop(line=69.5), _prop(is_consensus_line=False, line=80.5)],
                    "2026-09-29T14:00:00Z")
    append_snapshot(tmp_path, GAME_DAY, [_prop(line=72.5)], "2026-10-04T14:30:00Z")
    path = snapshot_path(tmp_path, GAME_DAY)
    assert path.name == "nfl_prop_snapshots_2026-09-29.jsonl"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write('{"torn": ')  # crashed writer
    rows = load_snapshots(path)
    assert len(rows) == 2  # alt line skipped, torn line skipped
    (move,) = movement_index(rows).values()
    assert (move["snapshots"], move["open_line"], move["last_line"]) == (2, 69.5, 72.5)
    assert move["open_books"] == {"draftkings": -110}


# --- weekly + pipeline ------------------------------------------------------


def test_remaining_week_dates_from_today_to_monday():
    events = [{"scheduledTime": t} for t in (
        "2026-10-02T00:15:00Z",  # Thu 8:15 PM ET
        "2026-10-04T17:00:00Z",  # Sun
        "2026-10-06T00:15:00Z",  # Mon 8:15 PM ET
        "2026-10-09T00:15:00Z",  # next Thu
    )]
    assert remaining_week_dates(events, date(2026, 9, 29)) == ["2026-10-01", "2026-10-04", "2026-10-05"]
    assert remaining_week_dates(events, date(2026, 10, 4)) == ["2026-10-04", "2026-10-05"]


def test_load_injury_report_distinguishes_missing_from_empty(tmp_path):
    assert load_injury_report(tmp_path) is None
    tape = tmp_path / "tape"
    tape.mkdir()
    report = tape / "prior_week.json"
    # A tape whose injury fetch failed still carries an empty "inactive" block.
    report.write_text(json.dumps({"teams": {}, "inactive": {}, "injury_report_loaded": False}),
                      encoding="utf-8")
    assert load_injury_report(tmp_path) is None
    report.write_text(json.dumps({"teams": {}, "inactive": {}}), encoding="utf-8")  # pre-marker tape
    assert load_injury_report(tmp_path) is None
    report.write_text(json.dumps({"teams": {}, "inactive": {}, "injury_report_loaded": True}),
                      encoding="utf-8")
    assert load_injury_report(tmp_path) == {}


def test_pipeline_run_writes_snapshot_and_traced_card(tmp_path):
    pipeline = NflPipeline(data_dir=tmp_path)
    summary = pipeline.run(
        date="2026-09-13",
        offline_fixtures_dir=FIXTURES_DIR,
        write_latest=False,
        reports_dir=tmp_path / "reports" / "NFL",
    )
    normalized = tmp_path / "NFL" / "normalized"
    payload = json.loads((normalized / "nfl_best_bets_2026-09-13.json").read_text(encoding="utf-8"))
    assert summary["best_bets_counts"] == payload["counts"]
    assert not (normalized / "nfl_best_bets_latest.json").exists()
    assert (normalized / "nfl_best_bets_2026-09-13.md").exists()
    assert "audit" in payload and payload["picks"] == sorted(payload["picks"], key=lambda p: p["rank"])
    for pick in payload["picks"]:
        assert set(pick["pillars"]) == set(PILLARS)
        assert pick["verdict"] != VALIDATED  # one snapshot: market movement is never verified
    snapshots = list((tmp_path / "NFL" / "snapshots").glob("nfl_prop_snapshots_*.jsonl"))
    assert len(snapshots) == 1


def test_run_week_forwards_reports_dir_to_each_slate_run(tmp_path, monkeypatch):
    """run_week's --reports-dir has to reach the per-slate run, not just the card.

    Each slate run writes reports of its own (alt floors, game script). Leaving
    reports_dir unset on the inner pipeline.run() sent those to ./reports/NFL
    relative to the working directory while the weekly card honoured the
    caller's directory -- so the option was silently half-applied, and a test
    run wrote into the repository.
    """
    from outlier_nfl.weekly import run_week

    monkeypatch.chdir(tmp_path)
    cwd_reports = tmp_path / "reports" / "NFL"
    reports_dir = tmp_path / "weekly_reports"
    pipeline = NflPipeline(data_dir=tmp_path / "data")
    events = json.loads((FIXTURES_DIR / "schedule.json").read_text(encoding="utf-8"))["events"]

    result = run_week(
        pipeline,
        date(2026, 9, 13),
        events=events,
        offline_fixtures_dir=FIXTURES_DIR,
        reports_dir=reports_dir,
    )

    assert result["dates"]
    assert Path(result["report"]).parent == reports_dir
    # Every per-slate report belongs under the caller's directory, and nothing
    # may land in a ./reports/NFL beside the working directory.
    assert sorted(p.name for p in reports_dir.glob("*_Alt_Floors.md"))
    assert not cwd_reports.exists()


def test_trace_failure_removes_stale_card_and_weekly_run_fails(tmp_path, monkeypatch):
    import outlier_nfl.pipeline as pipeline_mod
    from outlier_nfl.weekly import RequiredStageError, run_week

    normalized = tmp_path / "NFL" / "normalized"
    normalized.mkdir(parents=True)
    stale = normalized / "nfl_best_bets_2026-09-13.json"
    stale.write_text(json.dumps({"picks": [], "updated_at": "old"}), encoding="utf-8")

    def boom(_inputs):
        raise RuntimeError("trace exploded")

    monkeypatch.setattr(pipeline_mod, "build_best_bets", boom)
    pipeline = NflPipeline(data_dir=tmp_path)
    summary = pipeline.run(
        date="2026-09-13",
        offline_fixtures_dir=FIXTURES_DIR,
        write_latest=False,
        reports_dir=tmp_path / "reports" / "NFL",
    )
    assert "trace exploded" in summary["best_bets_error"]
    assert not stale.exists()

    # A write_latest run would have overwritten _latest, so the previous run's
    # card must not survive under the name readers treat as this run's.
    stale_latest = normalized / "nfl_best_bets_latest.json"
    stale_latest.write_text(json.dumps({"picks": [], "updated_at": "old"}), encoding="utf-8")
    summary = pipeline.run(
        date="2026-09-13",
        offline_fixtures_dir=FIXTURES_DIR,
        write_latest=True,
        reports_dir=tmp_path / "reports" / "NFL",
    )
    assert "trace exploded" in summary["best_bets_error"]
    assert not stale_latest.exists()
    events = json.loads((FIXTURES_DIR / "schedule.json").read_text(encoding="utf-8"))["events"]
    with pytest.raises(RequiredStageError, match="best_bets=FAILED"):
        run_week(pipeline, date(2026, 9, 13), events=events, offline_fixtures_dir=FIXTURES_DIR,
                 reports_dir=tmp_path / "reports")


def test_run_week_null_schedule_events_fails_instead_of_empty_card(tmp_path):
    """``"events": null`` from the schedule must not become an empty weekly card."""
    from outlier_nfl.weekly import run_week

    class _Client:
        def fetch_schedule(self):
            return {"events": None}

    class _Pipeline:
        def _get_client(self):
            return _Client()

    with pytest.raises(TypeError):
        run_week(_Pipeline(), date(2026, 10, 6), reports_dir=tmp_path)  # type: ignore[arg-type]
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("record", [
    {"venue": "outdoor", "wind_mph": None, "temp_f": None, "pass_adjustment": 0.0,
     "tags": [], "forecast_status": "no_window_hours", "venue_source": "schedule"},
    {"venue": "outdoor", "wind_mph": 8.0, "pass_adjustment": 0.0, "tags": [],
     "forecast_status": "partial_window", "venue_source": "schedule", "hours_in_window": 1},
    {"venue": "neutral", "pass_adjustment": 0.0, "tags": [], "forecast_status": "venue_unverified",
     "venue_source": "schedule"},
    {"venue": "retractable", "pass_adjustment": 0.0, "tags": [],
     "forecast_status": "venue_unverified", "venue_source": "static"},
    {"venue": "indoor", "pass_adjustment": 0.0, "tags": [], "forecast_status": "not_needed",
     "venue_source": "static"},
    {"venue": "outdoor", "wind_mph": 6.0, "pass_adjustment": 0.0, "tags": []},  # no provenance
])
def test_unverified_weather_never_verifies_the_pillar(record):
    """F21 (#227): weather present but unproven leaves injury_weather MISSING."""
    payload = build_best_bets(_inputs(weather=[{"event_id": "E1", **record}]))
    pillar = _pick(payload)["pillars"]["injury_weather"]
    assert pillar["status"] == MISSING
    assert any(n.startswith("weather not verified") for n in pillar["notes"])


def test_schedule_confirmed_indoor_venue_verifies_without_a_forecast():
    rec = {"event_id": "E1", "venue": "indoor", "pass_adjustment": 0.0, "tags": [],
           "forecast_status": "not_needed", "venue_source": "schedule"}
    payload = build_best_bets(_inputs(weather=[rec]))
    assert _pick(payload)["pillars"]["injury_weather"]["status"] == VERIFIED


def test_player_team_identity_gate_quarantines_missing_identity():
    props = [_prop(player_id=""), _prop("UNDER", player_id="")]
    pick = _pick(build_best_bets(_inputs(props=props)))
    assert pick["pillars"]["injury_weather"]["evidence"]["player_team_identity_gate"] == "QUARANTINED"
    assert pick["pillars"]["injury_weather"]["status"] == MISSING
    assert pick["verdict"] == PROVISIONAL


def test_questionable_player_is_quarantined_as_provisional():
    payload = build_best_bets(_inputs(questionable_by_team={"PHI": ["A.J. Brown"]}))
    pick = _pick(payload)
    assert pick["pillars"]["injury_weather"]["status"] == ESTIMATED
    assert pick["pillars"]["injury_weather"]["evidence"]["injury_confidence_gate"] == "QUARANTINED_QUESTIONABLE"
    assert pick["verdict"] == PROVISIONAL
    assert pick["stake_fraction"] == 0.0


def test_vacated_carries_blocks_combo_and_long_rush_unders():
    shipley_under = _prop(
        player_name="Will Shipley",
        player_id="p_shipley",
        market="RUSH_REC_YDS",
        position="UNDER",
        line=52.5,
    )
    shipley_over = _prop(
        player_name="Will Shipley",
        player_id="p_shipley",
        market="RUSH_REC_YDS",
        position="OVER",
        line=52.5,
    )
    scripts = [{
        "event_id": "E1", "home_team": "PHI", "away_team": "DAL",
        "prop_signals": [{
            "event_id": "E1", "player_name": "Will Shipley", "team": "PHI",
            "market": "RUSH_YDS", "side": "OVER", "tag": "VACATED_CARRIES",
            "reason": "Saquon Barkley Out", "confidence": "HIGH", "volume_adjustment": 0.25,
        }],
    }]
    payload = build_best_bets(_inputs(props=[shipley_under, shipley_over], scripts=scripts))
    under_pick = _pick(payload, "UNDER")
    assert under_pick["pillars"]["opportunity"]["status"] == CONTRADICTS
    assert under_pick["verdict"] == REJECTED


def test_zero_hit_rate_longshot_td_is_rejected_not_validated():
    td_over = _prop(
        market="ANYTIME_TD",
        position="OVER",
        line=0.5,
        odds=750,
        implied=11.76,
        l5_hit_rate=0.0,
        l10_hit_rate=0.0,
        season_hit_rate=0.0,
    )
    td_under = _prop(
        market="ANYTIME_TD",
        position="UNDER",
        line=0.5,
        odds=-1200,
        implied=92.31,
        l5_hit_rate=1.0,
        l10_hit_rate=1.0,
        season_hit_rate=1.0,
    )
    payload = build_best_bets(_inputs(props=[td_over, td_under]))
    over_pick = _pick(payload, "OVER")
    assert over_pick["pillars"]["historical"]["status"] == CONTRADICTS
    assert over_pick["pillars"]["price"]["status"] == CONTRADICTS
    assert over_pick["verdict"] == REJECTED


def test_same_player_correlation_guard_caps_one_validated_pick_per_player():
    from outlier_nfl.snapshots import prop_key

    p1_over = _prop(market="TARGETS", line=7.5, odds=-110, implied=52.381)
    p1_under = _prop("UNDER", market="TARGETS", line=7.5, odds=-110, implied=52.381)
    p2_over = _prop(market="REC", line=5.5, odds=-110, implied=52.381)
    p2_under = _prop("UNDER", market="REC", line=5.5, odds=-110, implied=52.381)
    movement = {
        prop_key(p1_over): {
            "snapshots": 2, "open_taken_at": "2026-09-29T14:00:00Z", "open_line": 7.5,
            "open_odds": -100, "open_implied": 50.0, "last_taken_at": "2026-10-04T14:30:00Z",
            "last_line": 7.5, "last_odds": -110, "last_implied": 52.4,
        },
        prop_key(p2_over): {
            "snapshots": 2, "open_taken_at": "2026-09-29T14:00:00Z", "open_line": 5.5,
            "open_odds": -100, "open_implied": 50.0, "last_taken_at": "2026-10-04T14:30:00Z",
            "last_line": 5.5, "last_odds": -110, "last_implied": 52.4,
        },
    }
    payload = build_best_bets(_inputs(props=[p1_over, p1_under, p2_over, p2_under], movement=movement))
    validated = [p for p in payload["picks"] if p["verdict"] == VALIDATED]
    assert len(validated) == 1
    provisional_same = [
        p for p in payload["picks"]
        if p["position"] == "OVER" and p["verdict"] == PROVISIONAL
    ]
    assert len(provisional_same) == 1
    assert "correlation:CORRELATED_SAME_PLAYER" in provisional_same[0]["gaps"]
    # A correlation downgrade must clear BOTH stake fields. kelly_stake_fraction is
    # the "what quarter-Kelly would have done" arm in outlier_nfl.trial_scorecard, and
    # Kelly would have been held back by this same gate, so leaving it set would make
    # the Kelly comparison count a pick nobody could bet.
    assert provisional_same[0]["stake_fraction"] == 0.0
    assert provisional_same[0]["kelly_stake_fraction"] == 0.0
    # The demoted pick was never sized, so neither stake survives the demotion.
    assert provisional_same[0]["stake_fraction"] == 0.0
    assert provisional_same[0]["kelly_stake_fraction"] == 0.0
    assert validated[0]["kelly_stake_fraction"] > 0.0


def test_prop_without_any_hit_rate_consumes_no_opportunity_sources():
    """A prop dropped for want of a hit rate must not appear in the audit as a candidate."""
    orphan = _prop(
        player_name="Zz Nohistory", player_id="p9",
        l5_hit_rate=None, l10_hit_rate=None, l20_hit_rate=None, season_hit_rate=None,
    )
    payload = build_best_bets(_inputs(props=[orphan]))
    audit = payload["audit"]
    assert payload["picks"] == []
    assert audit["candidate_players"] == 0
    assert audit["candidates_without_ngs"] == []
    assert audit["external_sources"]["ngs"]["consumed_keys"] == 0


# --- Upgrade B win-rate gates & bug fixes -----------------------------------


def test_line_move_chase_caps_at_provisional_instead_of_boosting():
    """Chasing a line that already moved >=0.5 toward our side must not validate or boost."""
    pick = _pick(build_best_bets(_inputs(movement=_movement(open_line=4.5, last_line=5.5))))
    mkt = pick["pillars"]["market"]
    assert mkt["status"] == ESTIMATED
    assert mkt["delta"] == 0.0
    assert mkt["evidence"]["line_move_chase"] is True
    assert pick["verdict"] == PROVISIONAL
    assert pick["stake_fraction"] == 0.0


def test_price_move_only_on_stable_line_verifies_and_boosts():
    """Price-only steam on an unmoved line earns VERIFIED + positive delta."""
    pick = _pick(build_best_bets(_inputs(movement=_movement(open_line=5.5, last_line=5.5, open_implied=50.0, last_implied=52.4))))
    mkt = pick["pillars"]["market"]
    assert mkt["status"] == VERIFIED
    assert mkt["delta"] == pytest.approx(0.01)
    assert pick["verdict"] == VALIDATED


def test_sub_one_percent_implied_move_stays_in_percentage_points():
    """0.99 -> 0.50 is -0.49 pts, the same unit as 52.00 -> 52.49."""
    longshot = _pick(build_best_bets(_inputs(movement=_movement(open_implied=0.99, last_implied=0.50))))
    ordinary = _pick(build_best_bets(_inputs(movement=_movement(open_implied=52.00, last_implied=52.49))))
    assert longshot["pillars"]["market"]["evidence"]["implied_move_pts"] == -0.49
    assert ordinary["pillars"]["market"]["evidence"]["implied_move_pts"] == 0.49
    assert longshot["pillars"]["market"]["status"] == VERIFIED
    assert ordinary["pillars"]["market"]["status"] == VERIFIED
    assert longshot["verdict"] == ordinary["verdict"] == VALIDATED


@pytest.mark.parametrize(
    ("rates", "expected_token"),
    [
        ({"l5_hit_rate": 0.4, "l10_hit_rate": 0.8, "season_hit_rate": 0.8}, "L5"),
        ({"l5_hit_rate": 0.8, "l10_hit_rate": 0.6, "season_hit_rate": 0.8}, "L10"),
        ({"l5_hit_rate": 0.8, "l10_hit_rate": 0.8, "season_hit_rate": 0.6}, "season"),
    ],
)
def test_multi_window_convergence_caps_cooling_or_weak_season_at_provisional(rates, expected_token):
    props = [_prop(**rates), _prop("UNDER")]
    pick = _pick(build_best_bets(_inputs(props=props)))
    hist = pick["pillars"]["historical"]
    assert hist["status"] == ESTIMATED
    assert any(expected_token in note for note in hist["notes"])
    assert pick["verdict"] == PROVISIONAL


def test_market_prior_beta_shrinkage_uses_real_games_played():
    """Standard -110 prop uses market_prior (kappa=12) and real usage_games, not Laplace(a=2)."""
    pick = _pick(build_best_bets(_inputs()))
    hist_ev = pick["pillars"]["historical"]["evidence"]
    assert hist_ev["shrink_method"] == "market_prior"
    assert hist_ev["shrink_kappa"] == 12.0
    assert hist_ev["games_played_effective"] == 3
    # With emp ~0.785, n=3, prior=0.5, kappa=12 -> base_p = (0.785*3 + 6) / 15 = 0.557 (not ~0.714 Laplace!)
    assert 0.53 < pick["base_p"] < 0.60


@pytest.mark.parametrize(
    "bad_odds, bad_imp, opp_odds, opp_imp",
    [(145, 40.82, -175, 63.64), (-180, 64.29, 150, 40.0)],
)
def test_odds_outside_validated_band_capped_at_provisional(bad_odds, bad_imp, opp_odds, opp_imp):
    props = [
        _prop(odds=bad_odds, implied=bad_imp, l5_hit_rate=0.95, l10_hit_rate=0.95, season_hit_rate=0.95),
        _prop("UNDER", odds=opp_odds, implied=opp_imp),
    ]
    usage = [{"player": "A.J. Brown", "team": "PHI", "games": 10, "target_share": 0.27,
              "carry_share": 0.0, "targets_pg": 9.0, "carries_pg": 0.0}]
    pick = _pick(build_best_bets(_inputs(props=props, usage_players=usage)))
    assert pick["pillars"]["price"]["evidence"]["ev_at_quote_positive"] is True
    assert pick["pillars"]["price"]["status"] == ESTIMATED
    assert any("outside validated band" in n for n in pick["pillars"]["price"]["notes"])
    assert pick["verdict"] == PROVISIONAL


@pytest.mark.parametrize("mkt", ["REC_YDS", "PASS_YDS", "RUSH_YDS", "RUSH_REC_YDS", "PASS_RUSH_YDS"])
def test_continuous_yardage_over_capped_at_provisional(mkt):
    over = _prop(market=mkt, line=65.5, l5_hit_rate=0.9, l10_hit_rate=0.9, season_hit_rate=0.9)
    under = _prop("UNDER", market=mkt, line=65.5)
    pillar = _price(over, 0.72, _by_line(over, under))
    assert pillar.status == ESTIMATED
    assert any("continuous yardage OVER" in n for n in pillar.notes)


def test_continuous_yardage_under_still_validates():
    from outlier_nfl.snapshots import prop_key

    over = _prop("OVER", market="REC_YDS", line=70.5, l5_hit_rate=0.2, l10_hit_rate=0.2, season_hit_rate=0.2)
    under = _prop("UNDER", market="REC_YDS", line=70.5, l5_hit_rate=0.8, l10_hit_rate=0.8, season_hit_rate=0.8)
    movement = {
        prop_key(under): {
            "snapshots": 2, "open_taken_at": "2026-09-29T14:00:00Z", "open_line": 70.5,
            "open_odds": -100, "open_implied": 50.0, "last_taken_at": "2026-10-04T14:30:00Z",
            "last_line": 70.5, "last_odds": -110, "last_implied": 52.4,
        }
    }
    pick = _pick(build_best_bets(_inputs(props=[over, under], movement=movement)), "UNDER")
    assert pick["pillars"]["price"]["status"] == VERIFIED
    assert pick["verdict"] == VALIDATED


def test_int_market_negates_opponent_pass_epa_sign():
    """Bad pass defense (+pass_epa_z) must reduce INT OVER probability, not boost it."""
    int_over = _prop(player_name="Jalen Hurts", player_id="qb1", market="INT", position="OVER", line=0.5)
    int_under = _prop(player_name="Jalen Hurts", player_id="qb1", market="INT", position="UNDER", line=0.5)
    ext = _external() + [
        {"source": "ngs", "kind": "passing", "week": w, "player": "Jalen Hurts", "team": "PHI", "attempts": 30}
        for w in (1, 2, 3)
    ]
    payload = build_best_bets(_inputs(props=[int_over, int_under], external_metrics=ext))
    over = _pick(payload, "OVER")
    under = _pick(payload, "UNDER")
    # DAL has +pass_epa_z (bad pass defense): OVER INT gets negative delta, UNDER INT gets positive delta
    assert over["pillars"]["matchup"]["evidence"]["epa_sign_inverted"] is True
    assert over["pillars"]["matchup"]["evidence"]["epa_delta"] < 0
    assert under["pillars"]["matchup"]["evidence"]["epa_delta"] > 0


def test_opportunity_role_surge_contradicts_under():
    """A >=1.5x recent usage surge must reject UNDER picks symmetrically to role_collapse on OVER."""
    ext = [r for r in _external() if not (r.get("source") == "ngs" and r.get("player") == "A.J. Brown")]
    for week, targets in ((1, 4), (2, 5), (3, 14)):  # avg=7.67, last=14 >= 1.5*7.67
        ext.append({"source": "ngs", "kind": "receiving", "week": week, "player": "A.J. Brown",
                    "team": "PHI", "targets": targets, "avg_separation": 3.0})
    under = _prop("UNDER", l5_hit_rate=0.8, l10_hit_rate=0.8, season_hit_rate=0.8)
    over = _prop("OVER", l5_hit_rate=0.2, l10_hit_rate=0.2, season_hit_rate=0.2)
    pick = _pick(build_best_bets(_inputs(props=[over, under], external_metrics=ext)), "UNDER")
    assert pick["pillars"]["opportunity"]["evidence"]["role_surge"] is True
    assert pick["pillars"]["opportunity"]["status"] == CONTRADICTS
    assert pick["verdict"] == REJECTED


def test_opportunity_thin_sample_caps_at_provisional():
    """Fewer than 3 games of NGS/usage history caps opportunity at ESTIMATED."""
    ext = [r for r in _external() if not (r.get("source") == "ngs" and r.get("player") == "A.J. Brown")]
    ext.append({"source": "ngs", "kind": "receiving", "week": 1, "player": "A.J. Brown",
                "team": "PHI", "targets": 9, "avg_separation": 3.2})
    usage = [{"player": "A.J. Brown", "team": "PHI", "games": 1, "target_share": 0.25,
              "carry_share": 0.0, "targets_pg": 9.0, "carries_pg": 0.0}]
    pick = _pick(build_best_bets(_inputs(external_metrics=ext, usage_players=usage)))
    assert pick["pillars"]["opportunity"]["status"] == ESTIMATED
    assert pick["verdict"] == PROVISIONAL


def test_exchange_vs_retail_gap_filter_h_caps_outlier_exchange():
    """Exchange quote >4.5 implied pts better than retail median is capped at PROVISIONAL."""
    over = _prop(
        odds=130,
        implied=43.48,
        books=[
            {"book": "Novig", "odds": 130, "odds_raw": "+130"},
            {"book": "DraftKings", "odds": -110, "odds_raw": "-110"},
            {"book": "FanDuel", "odds": -112, "odds_raw": "-112"},
        ],
        l5_hit_rate=0.9,
        l10_hit_rate=0.9,
        season_hit_rate=0.9,
    )
    under = _prop("UNDER", odds=-110, implied=52.381)
    pillar = _price(over, 0.70, _by_line(over, under))
    assert pillar.evidence["exchange_retail_gap_pts"] > 4.5
    assert pillar.status == ESTIMATED
    assert any("Filter H" in n for n in pillar.notes)


def test_audit_records_upgrade_b_gates_and_stake_mode():
    payload = build_best_bets(_inputs())
    audit = payload["audit"]["upgrade_b"]
    assert audit["enabled_gates"] == list(UPGRADE_B_GATES)
    assert audit["stake_mode"] == "kelly"
    assert "audit_rules" not in payload["audit"]


def test_publication_checks_hold_affected_rows_and_cap_exposure():
    from outlier_nfl.best_bets import TraceInputs, apply_publication_checks

    def pick(event, player, scope="full_game"):
        return {
            "verdict": "VALIDATED", "gaps": [], "event_id": event,
            "event_starts_at": "2026-11-27T20:00:00Z", "player_name": player,
            "scope": scope, "market": "REC", "position": "OVER",
            "best_book": "HARDROCK", "best_odds": -110, "final_p": 0.60,
            "ev_per_unit": 0.14, "stake_fraction": 0.005, "kelly_stake_fraction": 0.01,
        }

    unsupported = pick("den-pit", "Independent Player", "first_half")
    update = pick("den-pit", "Independent Player")
    remaining = [pick(event, name) for event in ("den-pit", "other")
                 for name in ("Able", "Baker", "Clark", "Davis", "Evans", "Ford")]
    picks = [unsupported, update, *remaining]
    apply_publication_checks(picks, TraceInputs(
        props=[], run_date="2026-11-27", publication_capture_utc="2026-11-27T19:55:00Z",
    ))
    assert unsupported["gaps"] == ["publication:UNSUPPORTED_SETTLEMENT_SCOPE"]
    assert unsupported["stake_fraction"] == 0
    assert update["stake_fraction"] == 0.005
    assert sum(p["stake_fraction"] for p in picks if p["event_id"] == "den-pit") == 0.015
    assert sum(p["stake_fraction"] for p in picks) == pytest.approx(0.03)

    post_kickoff = pick("den-pit", "Independent Player")
    apply_publication_checks([post_kickoff], TraceInputs(
        props=[], run_date="2026-11-27", publication_capture_utc="2026-11-27T20:00:00Z",
    ))
    assert post_kickoff["gaps"] == ["publication:PRE_GAME_CAPTURE_REQUIRED"]
    assert post_kickoff["stake_fraction"] == 0


def test_publication_evidence_is_scoped_to_player_and_exact_price():
    from datetime import datetime, timezone

    from outlier_nfl.best_bets import _publication_evidence_holds

    decision = datetime(2026, 11, 27, 19, 55, tzinfo=timezone.utc)
    pick = {
        "event_id": "den-pit", "team": "PIT", "player_id": "warren",
        "market": "REC", "position": "OVER", "scope": "full_game",
        "line": 1.5, "best_book": "HARDROCK", "best_odds": -110,
    }
    provenance = {
        "observed_at": "2026-11-27T19:50:00Z", "expires_at": "2026-11-27T20:00:00Z",
        "source": "fixture",
    }
    active = {**pick, **provenance, "status": "active"}
    quote = {**pick, **provenance}
    evidence = {"availability": [active], "quotes": [quote]}
    assert _publication_evidence_holds(pick, evidence, decision) is None
    evidence["availability"].append({**active, "player_id": "pittman", "status": "inactive"})
    assert _publication_evidence_holds(pick, evidence, decision) is None
    evidence["quotes"].append({**quote, "best_odds": -120})
    assert _publication_evidence_holds(pick, evidence, decision) == "publication:EXACT_PRICE_UNVERIFIED"
    evidence["availability"].append({**active, "status": "inactive"})
    assert _publication_evidence_holds(pick, evidence, decision) == "publication:OFFICIAL_AVAILABILITY_UNVERIFIED"


def test_same_team_rush_cannibalization_gate():
    from outlier_nfl.snapshots import prop_key

    rb1_over = _prop(player_name="RB One", player_id="p_rb1", team="PHI", market="RUSH_ATT", line=45.5, odds=-110, implied=52.381)
    rb1_under = _prop("UNDER", player_name="RB One", player_id="p_rb1", team="PHI", market="RUSH_ATT", line=45.5, odds=-110, implied=52.381)
    rb2_over = _prop(player_name="RB Two", player_id="p_rb2", team="PHI", market="RUSH_ATT", line=35.5, odds=-110, implied=52.381)
    rb2_under = _prop("UNDER", player_name="RB Two", player_id="p_rb2", team="PHI", market="RUSH_ATT", line=35.5, odds=-110, implied=52.381)

    ext = _external()
    for e in ext:
        if e.get("source") == "pbp":
            e["rush_epa_per_play"] = 0.20 if e.get("team") == "DAL" else -0.10
    for w in (1, 2, 3):
        ext.append({"source": "ngs", "kind": "rushing", "week": w, "player": "RB One", "team": "PHI", "rush_attempts": 15})
        ext.append({"source": "ngs", "kind": "rushing", "week": w, "player": "RB Two", "team": "PHI", "rush_attempts": 12})

    usage = [
        {"player": "RB One", "team": "PHI", "games": 3, "carry_share": 0.45, "carries_pg": 15.0, "target_share": 0.0, "targets_pg": 0.0},
        {"player": "RB Two", "team": "PHI", "games": 3, "carry_share": 0.35, "carries_pg": 12.0, "target_share": 0.0, "targets_pg": 0.0},
    ]

    movement = {
        prop_key(rb1_over): {
            "snapshots": 2, "open_taken_at": "2026-09-29T14:00:00Z", "open_line": 45.5,
            "open_odds": -110, "open_implied": 52.4, "last_taken_at": "2026-10-04T14:30:00Z",
            "last_line": 45.5, "last_odds": -110, "last_implied": 52.4,
        },
        prop_key(rb2_over): {
            "snapshots": 2, "open_taken_at": "2026-09-29T14:00:00Z", "open_line": 35.5,
            "open_odds": -110, "open_implied": 52.4, "last_taken_at": "2026-10-04T14:30:00Z",
            "last_line": 35.5, "last_odds": -110, "last_implied": 52.4,
        },
    }

    payload = build_best_bets(_inputs(props=[rb1_over, rb1_under, rb2_over, rb2_under], movement=movement, external_metrics=ext, usage_players=usage))
    overs = [p for p in payload["picks"] if p["position"] == "OVER"]
    validated = [p for p in overs if p["verdict"] == VALIDATED]
    provisional = [p for p in overs if p["verdict"] == PROVISIONAL]

    assert len(validated) == 1
    assert len(provisional) == 1
    assert "correlation:CANNIBALIZED_SAME_TEAM_RUSH_OVER" in provisional[0]["gaps"]
    assert provisional[0]["stake_fraction"] == 0.0


def test_heavy_favorite_spread_exclusion_filter_rule_043():
    """RULE-NFL-043: Heavy favorite spreads <= -8.5 must be quarantined to PROVISIONAL."""
    from outlier_nfl.best_bets import build_best_bets, PROVISIONAL, prop_key
    
    spread_pick = _prop(
        player_name="Houston Texans",
        market="SPREAD",
        line=-10.5,
        position="AWAY",
        best_odds=-110,
        team="HOU",
        event_id="evt-hou-nyg",
        l5=1.0,
        l10=0.9,
    )
    opposite_pick = _prop(
        player_name="Houston Texans",
        market="SPREAD",
        line=-10.5,
        position="HOME",
        best_odds=-110,
        team="HOU",
        event_id="evt-hou-nyg",
        l5=0.0,
        l10=0.1,
    )
    
    movement = {
        prop_key(spread_pick): {
            "snapshots": 2, "open_taken_at": "2026-09-29T14:00:00Z", "open_line": -10.5,
            "open_odds": -110, "open_implied": 52.4, "last_taken_at": "2026-10-04T14:30:00Z",
            "last_line": -10.5, "last_odds": -110, "last_implied": 52.4,
        },
        prop_key(opposite_pick): {
            "snapshots": 2, "open_taken_at": "2026-09-29T14:00:00Z", "open_line": -10.5,
            "open_odds": -110, "open_implied": 52.4, "last_taken_at": "2026-10-04T14:30:00Z",
            "last_line": -10.5, "last_odds": -110, "last_implied": 52.4,
        },
    }
    
    payload = build_best_bets(_inputs(props=[spread_pick, opposite_pick], movement=movement))
    spreads = [p for p in payload["picks"] if str(p.get("market")).upper() == "SPREAD"]
    assert len(spreads) >= 1
    # Check that any -10.5 spread is never VALIDATED
    for s in spreads:
        if float(s.get("line") or 0) <= -8.5:
            assert s["verdict"] == PROVISIONAL
            assert s["stake_fraction"] == 0.0
            assert "market:HEAVY_FAVORITE_SPREAD_EXCLUDED" in s["gaps"]


def test_r_prop_01_bans_underdog_qb_pass_comp_and_att_under():
    """R-PROP-01: Ban PASS_COMP UNDER and PASS_ATT UNDER on +6.0+ underdogs and in SHOOTOUT scripts."""
    qb_comp_under = _prop(
        "UNDER",
        player_name="Aaron Rodgers",
        player_id="p_ar",
        team="PIT",
        opponent="TB",
        market="PASS_COMP",
        line=20.5,
        odds=-110,
        implied=52.381,
        l5_hit_rate=0.80,
        l10_hit_rate=0.80,
        season_hit_rate=0.75,
    )
    scripts = [{
        "event_id": "E1",
        "home_team": "TB",
        "away_team": "PIT",
        "home_spread": -7.5,  # PIT is +7.5 underdog (>= +6.0)
        "total": 44.5,
        "script_type": "COMPETITIVE",
        "prop_signals": [],
    }]
    payload = build_best_bets(_inputs(props=[qb_comp_under], scripts=scripts))
    pick = _pick(payload, "UNDER")
    assert pick["pillars"]["matchup"]["status"] == CONTRADICTS
    assert pick["pillars"]["matchup"]["evidence"]["underdog_pass_under_ban"] is True
    assert pick["verdict"] == REJECTED


def test_r_prop_02_requires_65_pct_carry_share_for_underdog_rb_rush_att_over():
    """R-PROP-02: Require >= 65% carry share before recommending RUSH_ATT OVER on +4.5+ underdogs."""
    rb_att_over = _prop(
        "OVER",
        player_name="Tony Pollard",
        player_id="p_tp",
        team="TEN",
        opponent="IND",
        market="RUSH_ATT",
        line=14.5,
        odds=-110,
        implied=52.381,
        l5_hit_rate=0.80,
        l10_hit_rate=0.80,
        season_hit_rate=0.75,
    )
    scripts = [{
        "event_id": "E1",
        "home_team": "IND",
        "away_team": "TEN",
        "home_spread": -6.5,  # TEN is +6.5 road underdog (>= +4.5)
        "total": 43.5,
        "script_type": "FRONT_RUNNER_GRIND",
        "prop_signals": [],
    }]
    usage = [{
        "player": "Tony Pollard",
        "team": "TEN",
        "games": 5,
        "target_share": 0.10,
        "carry_share": 0.54,  # < 0.65 threshold
        "targets_pg": 3.5,
        "carries_pg": 14.0,
    }]
    payload = build_best_bets(_inputs(props=[rb_att_over], scripts=scripts, usage_players=usage))
    pick = _pick(payload, "OVER")
    assert pick["pillars"]["opportunity"]["status"] == CONTRADICTS
    assert pick["pillars"]["opportunity"]["evidence"]["underdog_rb_carry_share_gate"] == "REJECTED_COMMITTEE"
    assert pick["verdict"] == REJECTED


def test_r_prop_04_weather_wind_blocks_long_rec_over_despite_80_pct_hit_rate():
    """R-PROP-04 / REMOVE #2: Never override active WEATHER_WIND with raw 80% L5/L10 hit rates."""
    long_rec = _prop(
        "OVER",
        player_name="Ryan Flournoy",
        player_id="p_rf",
        team="DAL",
        opponent="PHI",
        market="LONG_REC",
        line=16.5,
        odds=-110,
        implied=52.381,
        l5_hit_rate=0.80,
        l10_hit_rate=0.80,
        season_hit_rate=0.75,
    )
    windy = [{
        "event_id": "E1",
        "venue": "outdoor",
        "wind_mph": 15.0,
        "pass_adjustment": -0.06,
        "tags": ["WEATHER_WIND"],
        "forecast_status": "ok",
        "venue_source": "schedule",
        "hours_in_window": 4,
    }]
    payload = build_best_bets(_inputs(props=[long_rec], weather=windy))
    pick = _pick(payload, "OVER")
    assert pick["pillars"]["injury_weather"]["status"] == CONTRADICTS
    assert pick["pillars"]["injury_weather"]["evidence"]["injury_confidence_gate"] == "CONTRADICTS_WEATHER_WIND"
    assert pick["verdict"] == REJECTED


def test_r_prop_05_alpha_wr1_script_proof_requires_28_pct_target_share():
    """R-PROP-05: Raise ALPHA_WR1_SCRIPT_PROOF threshold to >= 28% target share."""
    # Default _inputs uses A.J. Brown with target_share=0.27 (< 0.28)
    pick_27 = _pick(build_best_bets(_inputs()), "OVER")
    assert pick_27["pillars"]["opportunity"]["evidence"]["alpha_wr1_script_proof"] is False

    usage_30 = [{
        "player": "A.J. Brown",
        "team": "PHI",
        "games": 3,
        "target_share": 0.30,
        "carry_share": 0.0,
        "targets_pg": 9.5,
        "carries_pg": 0.0,
    }]
    pick_30 = _pick(build_best_bets(_inputs(usage_players=usage_30)), "OVER")
    assert pick_30["pillars"]["opportunity"]["evidence"]["alpha_wr1_script_proof"] is True


def test_backup_te_and_prior_season_l10_contamination_rejected():
    """Backup TE2 (Cole Kmet behind starter Colston Loveland) with 50% season hit rate
    and low 2026 target share must be REJECTED on both historical and opportunity pillars.
    """
    kmet_over = _prop(
        player_name="Cole Kmet",
        player_id="00-0036290",
        team="CHI",
        opponent="MIN",
        matchup="MIN @ CHI",
        market="REC_YDS",
        position="OVER",
        line=9.5,
        odds=114,
        implied=46.73,
        l5_hit_rate=0.60,
        l10_hit_rate=0.70,
        season_hit_rate=0.50,
    )
    kmet_under = _prop(
        player_name="Cole Kmet",
        player_id="00-0036290",
        team="CHI",
        opponent="MIN",
        matchup="MIN @ CHI",
        market="REC_YDS",
        position="UNDER",
        line=9.5,
        odds=-145,
        implied=59.18,
        l5_hit_rate=0.40,
        l10_hit_rate=0.30,
        season_hit_rate=0.50,
    )
    usage = [
        {
            "player": "Cole Kmet",
            "team": "CHI",
            "position": "TE",
            "games": 4,
            "target_share": 0.0607,
            "carry_share": 0.0,
            "targets_pg": 1.75,
            "carries_pg": 0.0,
        },
        {
            "player": "Colston Loveland",
            "team": "CHI",
            "position": "TE",
            "games": 4,
            "target_share": 0.1462,
            "carry_share": 0.0,
            "targets_pg": 4.50,
            "carries_pg": 0.0,
        },
    ]
    tapes = {
        "CHI": {"te": "Colston Loveland", "qb": "Caleb Williams"},
        "MIN": {"pass_rush": 62.0, "pressure_rate": 0.28},
    }
    payload = build_best_bets(
        _inputs(
            props=[kmet_over, kmet_under],
            usage_players=usage,
            tapes=tapes,
            inactive={"CHI": [], "MIN": []},
        )
    )
    over_pick = _pick(payload, "OVER")
    assert over_pick["pillars"]["historical"]["status"] == CONTRADICTS
    assert over_pick["pillars"]["historical"]["evidence"]["prior_season_l10_contamination"] is True
    assert over_pick["pillars"]["opportunity"]["status"] == CONTRADICTS
    assert over_pick["pillars"]["opportunity"]["evidence"]["backup_role_gate"] == "REJECTED_BACKUP_TE"
    assert over_pick["pillars"]["opportunity"]["evidence"]["team_starter_te"] == "Colston Loveland"
    assert over_pick["verdict"] == REJECTED


def test_wind_veto_ignores_outdoor_wind_on_schedule_confirmed_indoor_venue():
    prop = _prop("OVER", market="LONG_REC", line=16.5)
    weather = [{"event_id": "E1", "venue": "indoor", "venue_source": "schedule",
                "wind_mph": 15.0, "pass_adjustment": 0.0, "tags": ["WEATHER_WIND"],
                "forecast_status": "not_needed"}]
    pick = _pick(build_best_bets(_inputs(props=[prop], weather=weather)), "OVER")
    assert pick["pillars"]["injury_weather"]["evidence"]["injury_confidence_gate"] != "CONTRADICTS_WEATHER_WIND"


@pytest.mark.parametrize("share", [None, float("nan"), float("inf"), -0.1, "invalid", 101])
def test_underdog_rush_attempt_over_quarantines_invalid_carry_share(share):
    prop = _prop("OVER", market="RUSH_ATT", line=14.5)
    scripts = [{"event_id": "E1", "home_team": "DAL", "away_team": "PHI",
                "home_spread": -6.5, "total": 43.5, "prop_signals": []}]
    usage = [{"player": "A.J. Brown", "team": "PHI", "games": 5,
              "targets_pg": 8.0, "carry_share": share}]
    for profiles in (usage, []):
        pick = _pick(build_best_bets(_inputs(props=[prop], scripts=scripts, usage_players=profiles)), "OVER")
        gate = pick["pillars"]["opportunity"]
        assert gate["status"] == "MISSING"
        assert gate["evidence"]["underdog_rb_carry_share_gate"] == "QUARANTINED_MISSING_CARRY_SHARE"
        assert pick["verdict"] != VALIDATED


@pytest.mark.parametrize(
    "market",
    [
        "INT",
        "INTERCEPTIONS_THROWN",
        "PASSING_INTERCEPTIONS",
        "ANYTIME_TD",
        "LONG_RUSH",
        "LONG_REC",
        "LONG_PASS",
        "FANTASY_SCORE",
        "FANTASY_SCORE_SLP",
        "FANTASY_SCORE_UD",
        "FANTASY_SCORE_PP",
    ],
)
@pytest.mark.parametrize("position", ["OVER", "UNDER"])
def test_excluded_prop_markets_are_permanently_rejected(market, position):
    prop = _prop(
        position,
        market=market,
        line=0.5,
        odds=110,
        implied=47.62,
        l5_hit_rate=1.0,
        l10_hit_rate=1.0,
        season_hit_rate=1.0,
    )
    payload = build_best_bets(_inputs(props=[prop]))
    pick = _pick(payload, position)
    assert pick["verdict"] == REJECTED
    assert pick["stake_fraction"] == 0.0
    assert pick["kelly_stake_fraction"] == 0.0
    assert "market:EXCLUDED_MARKET" in pick["gaps"]


def test_r_prop_07_shootout_rejects_high_rush_att_over():
    prop = _prop("OVER", market="RUSH_ATT", line=20.5)
    scripts = [{"event_id": "E1", "home_team": "DAL", "away_team": "PHI",
                "home_spread": -2.5, "total": 51.0, "prop_signals": []}]
    pick = _pick(build_best_bets(_inputs(props=[prop], scripts=scripts)), "OVER")
    assert pick["pillars"]["opportunity"]["status"] == CONTRADICTS
    assert pick["pillars"]["opportunity"]["evidence"]["shootout_rush_att_gate"] == "REJECTED_SHOOTOUT_HIGH_CARRY_LINE"
    assert pick["verdict"] == REJECTED


def test_board_exclusions_accept_only_eligible_market_codes():
    from outlier_nfl.best_bets import excluded_prop_market

    assert all(excluded_prop_market(m) for m in (" int ", "ANYTIME_TD", "FANTASY_SCORE_NEW", "LONG_REC"))
    assert not excluded_prop_market("REC_YDS")
    assert not excluded_prop_market("PASS_YDS")
