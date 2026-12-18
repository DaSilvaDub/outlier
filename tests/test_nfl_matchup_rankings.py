"""Automated tests for Matchup Advantage Rankings engine and reporting stage."""

import csv
from pathlib import Path

from outlier_nfl.matchup_rankings import (
    calc_advantage_score,
    calc_prob_exceeds,
    generate_matchup_rankings_pipeline,
    MatchupAdvantageCandidate,
    MatchupRankingsEngine,
    norm_cdf,
    render_positional_markdown,
    render_top_10_overall_markdown,
)
from outlier_nfl.stage_receipts import failing, receipt, run_status


def test_math_helpers():
    """Verify statistical and scoring calculations."""
    # Standard normal CDF
    assert abs(norm_cdf(0.0) - 0.5) < 1e-6
    assert norm_cdf(1.96) > 0.97
    assert norm_cdf(-1.96) < 0.03

    # Tail probability exceeds baseline
    p1 = calc_prob_exceeds(mu=110.0, baseline=100.0, sigma=20.0)
    p2 = calc_prob_exceeds(mu=120.0, baseline=100.0, sigma=20.0)
    assert p2 > p1
    assert p1 > 0.5

    # Degenerate sigma
    assert calc_prob_exceeds(105.0, 100.0, 0.0) == 1.0
    assert calc_prob_exceeds(95.0, 100.0, 0.0) == 0.0

    # Composite advantage score
    score_high = calc_advantage_score(boost_pct=40.0, prob_exceeds=0.88, volume_score=92.0, def_vuln_score=90.0)
    score_low = calc_advantage_score(boost_pct=5.0, prob_exceeds=0.55, volume_score=60.0, def_vuln_score=65.0)
    assert 0.0 <= score_high <= 100.0
    assert 0.0 <= score_low <= 100.0
    assert score_high > score_low


def test_inactive_player_filtering():
    """Verify inactive and IR players are strictly excluded from rankings."""
    engine = MatchupRankingsEngine(
        props=[],
        matchup_scripts=[
            {
                "home_team": "JAX",
                "away_team": "PHI",
                "event_id": "e1",
                "total": 42.0,
                "home_spread": -8.0,
            }
        ],
        usage_players=[
            {"player": "Saquon Barkley", "team": "PHI", "position": "RB", "rush_yds_pg": 85.0, "carries_pg": 18.0},
            {"player": "Will Shipley", "team": "PHI", "position": "RB", "rush_yds_pg": 24.5, "carries_pg": 5.2},
        ],
        rosters={"PHI": {"starting_qb": "Jalen Hurts"}},
        tapes={"PHI": {"qb": "Jalen Hurts", "pass_yards": 180.0}, "JAX": {"opp_rush_yards_allowed": 110.0}},
        weather_records=[],
        inactives_by_team={"PHI": ["Saquon Barkley"]},
        date_str="2026-10-11",
    )

    rbs = engine.evaluate_rbs()
    ranked_names = [rb.player for rb in rbs]
    assert "Saquon Barkley" not in ranked_names
    assert "Will Shipley" in ranked_names


def test_engine_evaluation_and_reports(tmp_path: Path):
    """Test full execution of generate_matchup_rankings_pipeline."""
    props = [
        {
            "player_name": "Brock Purdy",
            "market": "PASS_YDS",
            "position": "OVER",
            "is_consensus_line": True,
            "scope": "full_game",
            "line": 249.5,
            "best_odds": -110,
            "implied_probability": 52.4,
        },
        {
            "player_name": "Will Shipley",
            "market": "RUSH_YDS",
            "position": "OVER",
            "is_consensus_line": True,
            "scope": "full_game",
            "line": 39.5,
            "best_odds": 155,
            "implied_probability": 39.2,
        },
    ]

    matchup_scripts = [
        {
            "home_team": "SEA",
            "away_team": "SF",
            "event_id": "e_sf_sea",
            "total": 46.5,
            "home_spread": 3.0,
        },
        {
            "home_team": "JAX",
            "away_team": "PHI",
            "event_id": "e_phi_jax",
            "total": 42.0,
            "home_spread": -8.0,
        },
    ]

    usage_players = [
        {"player": "Will Shipley", "team": "PHI", "position": "RB", "rush_yds_pg": 24.5, "carries_pg": 5.2, "rec_yds_pg": 10.0, "targets_pg": 2.0},
        {"player": "Brandin Cooks", "team": "SF", "position": "WR", "rec_yds_pg": 45.0, "targets_pg": 5.5},
        {"player": "George Kittle", "team": "SF", "position": "TE", "rec_yds_pg": 55.0, "targets_pg": 6.0},
    ]

    rosters = {
        "SF": {"starting_qb": "Brock Purdy"},
        "SEA": {"starting_qb": "Sam Darnold"},
        "PHI": {"starting_qb": "Jalen Hurts"},
        "JAX": {"starting_qb": "Trevor Lawrence"},
    }

    tapes = {
        "SF": {"qb": "Brock Purdy", "pass_yards": 251.8, "opp_pass_yards_allowed": 210.0, "rush_yards": 130.0, "opp_rush_yards_allowed": 100.0},
        "SEA": {"qb": "Sam Darnold", "pass_yards": 240.0, "opp_pass_yards_allowed": 255.0, "rush_yards": 100.0, "opp_rush_yards_allowed": 115.0},
        "PHI": {"qb": "Jalen Hurts", "pass_yards": 180.0, "opp_pass_yards_allowed": 230.0, "rush_yards": 110.0, "opp_rush_yards_allowed": 120.0},
        "JAX": {"qb": "Trevor Lawrence", "pass_yards": 215.0, "opp_pass_yards_allowed": 235.0, "rush_yards": 115.0, "opp_rush_yards_allowed": 115.0},
    }

    weather_records = [
        {"event_id": "e_sf_sea", "venue": "outdoor", "wind_mph": 8.0, "precip_prob": 0.0, "pass_adjustment": 0.0},
        {"event_id": "e_phi_jax", "venue": "outdoor", "wind_mph": 6.0, "precip_prob": 5.0, "pass_adjustment": 0.0},
    ]

    result = generate_matchup_rankings_pipeline(
        props=props,
        matchup_scripts=matchup_scripts,
        usage_players=usage_players,
        rosters=rosters,
        tapes=tapes,
        weather_records=weather_records,
        inactives_by_team={"PHI": ["Saquon Barkley"]},
        staged_reports_dir=tmp_path,
        date_str="2026-10-11",
        suffix="2026-10-11",
    )

    assert result["status"] == "OK"
    assert result["count"] > 0
    assert len(result["top_10"]) <= 10

    # Verify generated report files exist on disk
    expected_files = [
        "2026-10-11_Top_5_QB_Matchups.md",
        "Top_5_QB_Matchups.md",
        "2026-10-11_Top_5_RB_Matchups.md",
        "Top_5_RB_Matchups.md",
        "2026-10-11_Top_5_WR_Matchups.md",
        "Top_5_WR_Matchups.md",
        "2026-10-11_Top_5_TE_Matchups.md",
        "Top_5_TE_Matchups.md",
        "2026-10-11_Top_10_Overall_Matchups.md",
        "Top_10_Overall_Matchups.md",
        "2026-10-11_Matchup_Boost_Rankings.csv",
        "Matchup_Boost_Rankings.csv",
    ]

    for fname in expected_files:
        p = tmp_path / fname
        assert p.exists(), f"Expected file {fname} not created"
        assert p.stat().st_size > 0, f"File {fname} is empty"
        if fname.endswith(".md"):
            assert "``" not in p.read_text(encoding="utf-8"), f"Double backticks in {fname}"

    # Verify CSV structure
    csv_file = tmp_path / "Matchup_Boost_Rankings.csv"
    with open(csv_file, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        assert "rank_overall" in reader.fieldnames
        assert "player" in reader.fieldnames
        assert "advantage_score" in reader.fieldnames
        assert "primary_stat" in reader.fieldnames
        rows = list(reader)
        assert len(rows) > 0


def test_stage_receipt_failure_behavior():
    """Verify failing matchup_rankings receipt causes non-OK run_status."""
    receipts = [
        receipt("schedule", "OK"),
        receipt("normalized_validation", "OK"),
        receipt("matchup_rankings", "FAILED", errors=["Synthetic simulation error"]),
    ]

    assert failing(receipts)
    status = run_status(receipts)
    assert status == "FAILED"


def test_write_latest_false_writes_only_suffixed_reports(tmp_path: Path):
    """Window / after-kickoff runs must not replace the rolling un-suffixed reports (F11)."""
    kwargs = dict(
        props=[], matchup_scripts=[], usage_players=[], rosters={}, tapes={}, weather_records=[],
        date_str="2026-10-11_1pm", suffix="2026-10-11_1pm",
    )
    windowed = tmp_path / "windowed"
    generate_matchup_rankings_pipeline(staged_reports_dir=windowed, write_latest=False, **kwargs)
    names = {p.name for p in windowed.iterdir()}
    assert names and all(n.startswith("2026-10-11_1pm_") for n in names)

    full = tmp_path / "full"
    generate_matchup_rankings_pipeline(staged_reports_dir=full, **kwargs)
    assert {"Matchup_Boost_Rankings.csv", "Top_10_Overall_Matchups.md"} <= {p.name for p in full.iterdir()}


def _seattle_engine(
    inactives: dict[str, list[str]] | None,
    props: list[dict[str, object]] | None = None,
) -> MatchupRankingsEngine:
    """Engine for one game whose usage names carry suffixes / punctuation."""
    return MatchupRankingsEngine(
        props=props or [],
        matchup_scripts=[
            {
                "home_team": "SEA",
                "away_team": "ARI",
                "event_id": "e_ari_sea",
                "total": 44.0,
                "home_spread": -3.0,
            }
        ],
        usage_players=[
            {"player": "Kenneth Walker III", "team": "SEA", "position": "RB",
             "rush_yds_pg": 78.0, "carries_pg": 17.0},
            {"player": "Zach Charbonnet", "team": "SEA", "position": "RB",
             "rush_yds_pg": 26.0, "carries_pg": 6.0},
            {"player": "A.J. Brown", "team": "SEA", "position": "WR",
             "rec_yds_pg": 72.0, "targets_pg": 8.0},
        ],
        rosters={"SEA": {"starting_qb": "Sam Darnold"}},
        tapes={
            "SEA": {"qb": "Sam Darnold", "pass_yards": 230.0},
            "ARI": {"opp_rush_yards_allowed": 120.0, "opp_pass_yards_allowed": 240.0},
        },
        weather_records=[],
        inactives_by_team=inactives,
        date_str="2026-10-18",
    )


def test_inactive_filtering_normalizes_suffixes_and_punctuation():
    """The injury report's full_name must exclude usage's player_display_name.

    nflverse spells the two columns differently (suffixes, initials), so an
    exact-string match let an inactive player stay in the published rankings.
    """
    engine = _seattle_engine({"SEA": ["Kenneth Walker", "AJ Brown"]})

    assert engine.is_player_inactive("Kenneth Walker III", "SEA")
    assert engine.is_player_inactive("A.J. Brown", "SEA")
    assert not engine.is_player_inactive("Zach Charbonnet", "SEA")

    assert "Kenneth Walker III" not in [c.player for c in engine.evaluate_rbs()]
    assert "A.J. Brown" not in [c.player for c in engine.evaluate_wrs()]


def test_inactive_starting_qb_is_excluded_across_name_spellings():
    """A starting QB ruled out under a differently punctuated name is not ranked."""
    assert _seattle_engine(None).evaluate_qbs()[0].player == "Sam Darnold"
    assert _seattle_engine({"SEA": ["Sam Darnold."]}).evaluate_qbs() == []


def test_vacated_backfield_boost_survives_a_name_spelling_difference():
    """The out RB's volume must still transfer when the two sources disagree."""
    def charbonnet(engine: MatchupRankingsEngine) -> float:
        rbs = {c.player: c for c in engine.evaluate_rbs()}
        return rbs["Zach Charbonnet"].matchup_proj

    with_partner_out = charbonnet(_seattle_engine({"SEA": ["Kenneth Walker"]}))
    everyone_active = charbonnet(_seattle_engine(None))
    assert with_partner_out > everyone_active


def test_vacated_backfield_boost_does_not_cross_teams():
    """An out player's volume must come from his own team's usage profile.

    Two players on a slate can share a normalized name key, so a slate-wide
    usage index credited one team's inactive RB with another team's carries.
    """
    def engine(usage_players: list[dict]) -> MatchupRankingsEngine:
        return MatchupRankingsEngine(
            props=[],
            matchup_scripts=[
                {"home_team": "SEA", "away_team": "ARI", "event_id": "e_ari_sea",
                 "total": 44.0, "home_spread": -3.0}
            ],
            usage_players=usage_players,
            rosters={},
            tapes={"ARI": {"opp_rush_yards_allowed": 120.0},
                   "SEA": {"opp_rush_yards_allowed": 120.0}},
            weather_records=[],
            # Ruled out on SEA, but only ARI carries a usage profile for the name.
            inactives_by_team={"SEA": ["Chris Rodriguez"]},
            date_str="2026-10-18",
        )

    sea_rb = {"player": "Zach Charbonnet", "team": "SEA", "position": "RB",
              "rush_yds_pg": 26.0, "carries_pg": 6.0}
    ari_homonym = {"player": "Chris Rodriguez Jr.", "team": "ARI", "position": "RB",
                   "rush_yds_pg": 70.0, "carries_pg": 15.0}

    def charbonnet(e: MatchupRankingsEngine) -> float:
        return {c.player: c for c in e.evaluate_rbs()}["Zach Charbonnet"].matchup_proj

    assert charbonnet(engine([sea_rb, ari_homonym])) == charbonnet(engine([sea_rb]))


def _spread_engine() -> MatchupRankingsEngine:
    """JAX hosts PHI as an 8-point favorite; both sides carry identical tape.

    ``home_spread`` is the home team's handicap in standard notation (negative
    means the home team is favored, see ``matchup._market_context``), so the only
    thing separating the two teams here is which side of the spread they are on.
    """
    return MatchupRankingsEngine(
        props=[],
        matchup_scripts=[
            {
                "home_team": "JAX",
                "away_team": "PHI",
                "event_id": "e_phi_jax",
                "total": 42.0,
                "home_spread": -8.0,
            }
        ],
        usage_players=[
            {
                "player": f"{team} RB",
                "team": team,
                "position": "RB",
                "rush_yds_pg": 100.0,
                "carries_pg": 18.0,
                "rec_yds_pg": 10.0,
            }
            for team in ("JAX", "PHI")
        ],
        rosters={"JAX": {"starting_qb": "Trevor Lawrence"}, "PHI": {"starting_qb": "Jalen Hurts"}},
        tapes={
            team: {
                "pass_yards": 220.0,
                "rush_yards": 100.0,
                "opp_pass_yards_allowed": 229.5,
                "opp_rush_yards_allowed": 115.0,
            }
            for team in ("JAX", "PHI")
        },
        weather_records=[],
        inactives_by_team={},
        date_str="2026-10-16",
    )


def test_game_script_boosts_land_on_the_right_side_of_the_spread():
    """The dog throws and the favorite runs -- the engine must not swap them.

    ``team_spread`` was the negation of this team's own spread, so the branches
    (written for standard notation) fired backwards: the favorite drew the
    catch-up passing boost while its back took the trailing-team rush haircut.
    """
    engine = _spread_engine()

    qbs = {c.team: c for c in engine.evaluate_qbs()}
    # The 8-point dog throws to catch up: +0.03 pass volume vs the favorite's +0.01.
    assert qbs["PHI"].matchup_proj > qbs["JAX"].matchup_proj

    rbs = {c.team: c for c in engine.evaluate_rbs()}
    # The favorite grinds (+0.04); the dog abandons the run (-0.02).
    assert rbs["JAX"].matchup_proj > rbs["PHI"].matchup_proj
    assert rbs["PHI"].matchup_proj < 100.0


def test_published_team_spread_uses_standard_notation():
    """A published "spread" must read as the handicap, not its negation."""
    engine = _spread_engine()

    qbs = {c.team: c for c in engine.evaluate_qbs()}
    assert "-8.0" in qbs["JAX"].tactical_drivers["game_script"]
    assert "+8.0" in qbs["PHI"].tactical_drivers["game_script"]

    rbs = {c.team: c for c in engine.evaluate_rbs()}
    assert "-8.0" in rbs["JAX"].tactical_drivers["game_script"]
    assert "+8.0" in rbs["PHI"].tactical_drivers["game_script"]


# The props feed spells these players without the suffix / with the initials run
# together; usage carries "Kenneth Walker III" and "A.J. Brown".
_SEATTLE_CONSENSUS_PROPS: list[dict[str, object]] = [
    {
        "player_name": "Kenneth Walker",
        "market": "RUSH_YDS",
        "position": "OVER",
        "is_consensus_line": True,
        "scope": "full_game",
        "line": 64.5,
        "best_odds": -115,
        "implied_probability": 53.5,
    },
    {
        "player_name": "AJ Brown",
        "market": "REC",
        "position": "OVER",
        "is_consensus_line": True,
        "scope": "full_game",
        "line": 5.5,
        "best_odds": 105,
        "implied_probability": 48.8,
    },
]


def test_consensus_prop_lookup_normalizes_suffixes_and_punctuation():
    """The props feed's player_name must join usage's player_display_name.

    A raw-string lookup missed the consensus line whenever the two sources
    spell the player differently, and the ranked player was published with an
    "N/A" line and odds even though a line existed.
    """
    engine = _seattle_engine(None, _SEATTLE_CONSENSUS_PROPS)

    walker = engine.consensus_prop("Kenneth Walker III", "RUSH_YDS")
    assert walker is not None and walker["line"] == 64.5
    brown = engine.consensus_prop("A.J. Brown", "REC")
    assert brown is not None and brown["line"] == 5.5

    # Still no cross-player match, and still market-specific.
    assert engine.consensus_prop("Zach Charbonnet", "RUSH_YDS") is None
    assert engine.consensus_prop("Kenneth Walker III", "REC") is None


def test_ranked_candidate_carries_the_consensus_line_across_spellings():
    """The published candidate gets line, odds and implied, not "N/A"."""
    engine = _seattle_engine(None, _SEATTLE_CONSENSUS_PROPS)

    walker = {c.player: c for c in engine.evaluate_rbs()}["Kenneth Walker III"]
    assert walker.prop_line == 64.5
    assert walker.prop_odds == -115
    assert walker.prop_implied == 53.5

    report = render_positional_markdown(
        "TOP 5 RUNNING BACK MATCHUP BOOSTS", [walker], "2026-10-19"
    )
    assert "| **Market Implied Probability** | **53.5%** | Retail implied (includes vig) |" in report
    assert "Devigged" not in report

    brown = {c.player: c for c in engine.evaluate_wrs()}["A.J. Brown"]
    assert brown.prop_line == 5.5
    assert brown.prop_odds == 105


def _negative_boost_qb_engine() -> MatchupRankingsEngine:
    """One-game slate where the visiting QB draws an elite pass defense.

    A single-game slate (Thursday or Monday night) publishes every QB it finds,
    because the positional reports take the top five of whatever the slate has.
    """
    return MatchupRankingsEngine(
        props=[],
        matchup_scripts=[
            {
                "home_team": "SF",
                "away_team": "SEA",
                "event_id": "e_sea_sf",
                "total": 41.5,
                "home_spread": -1.0,
            }
        ],
        usage_players=[],
        rosters={"SF": {"starting_qb": "Brock Purdy"}, "SEA": {"starting_qb": "Sam Darnold"}},
        tapes={
            "SF": {"pass_yards": 260.0, "opp_pass_yards_allowed": 240.0, "pressure_rate": 0.30},
            "SEA": {"pass_yards": 215.0, "opp_pass_yards_allowed": 150.0, "pressure_rate": 0.40},
        },
        weather_records=[],
        inactives_by_team={},
        date_str="2026-10-19",
    )


def test_negative_boosts_render_with_their_own_sign():
    """A ranked player projected below his average must not read as a boost.

    The renderers used to hard-code the plus sign, so a QB facing a top pass
    defense was published as ``+-10.0%`` / ``+-26.0`` in ``Top_5_QB_Matchups.md``
    and ``Top_10_Overall_Matchups.md``.
    """
    engine = _negative_boost_qb_engine()
    qbs = engine.evaluate_qbs()
    down = [c for c in qbs if c.player == "Brock Purdy"]
    assert down, "the QB facing the elite pass defense must still be ranked"
    assert down[0].boost_pct < 0.0
    assert down[0].expected_increase < 0.0
    assert down[0].matchup_specific_boost < 0.0
    assert any(s.boost_pct < 0.0 for s in down[0].secondary_advantages)

    positional = render_positional_markdown("TOP 5 QUARTERBACK MATCHUP BOOSTS", qbs, "2026-10-19")
    overall = render_top_10_overall_markdown(qbs, "2026-10-19")
    for report in (positional, overall):
        assert "+-" not in report
    assert f"**{down[0].boost_pct:+}%**" in positional
    assert f"**{down[0].expected_increase:+}**" in positional
    assert f"**{down[0].boost_pct:+}%**" in overall

    # A gain still carries its plus sign.
    up = [c for c in qbs if c.player == "Sam Darnold"]
    assert up and up[0].boost_pct > 0.0
    assert f"**+{up[0].boost_pct}%**" in positional


def _vigged_implied_candidate(prop_implied: float) -> MatchupAdvantageCandidate:
    """One ranked player whose book price still includes the vig."""
    return MatchupAdvantageCandidate(
        player="Sam Darnold",
        team="SEA",
        position="QB",
        opponent="SF",
        is_home=False,
        primary_stat="Passing Yards",
        primary_market="PASS_YDS",
        season_avg=215.0,
        neutral_proj=220.0,
        matchup_proj=230.0,
        expected_increase=15.0,
        boost_pct=7.0,
        matchup_specific_boost=10.0,
        prob_exceeds=0.62,
        prob_pct=62.0,
        advantage_score=71.0,
        confidence_tier="TIER_2_STRONG",
        volume_score=80.0,
        def_vuln_score=70.0,
        tactical_drivers={
            "def_vuln": "n/a",
            "personnel": "n/a",
            "injuries": "n/a",
            "game_script": "n/a",
            "weather": "n/a",
            "role": "n/a",
        },
        prop_line=230.5,
        prop_odds=-110,
        prop_implied=prop_implied,
    )


def test_rendered_matchup_markdown_does_not_call_vigged_implied_devigged():
    """prop_implied is the raw book price. -110 is 52.381% (prints 52.4%), not a fair 50%."""
    candidate = _vigged_implied_candidate(52.381)
    positional = render_positional_markdown(
        "TOP 5 QUARTERBACK MATCHUP BOOSTS", [candidate], "2026-10-19"
    )
    overall = render_top_10_overall_markdown([candidate], "2026-10-19")

    assert "Devigged" not in positional
    assert "Devigged" not in overall
    assert (
        "| **Market Implied Probability** | **52.4%** | Retail implied (includes vig) |"
        in positional
    )
    assert "**Retail implied (includes vig):** `52.4%`" in overall


def test_r_data_01_raw_injury_feed_rows_never_print_as_designated_inactives():
    """R-DATA-01 / #289: cumulative injury-report rows are never defensive inactives.

    Only the separately verified defensive-starter list supports scoring; without it the
    narrative says availability is unverified and no injury boost applies.
    """
    raw_ari_rows = [f"Reserve Player {a} {b}" for a in "abcdefg" for b in "abcdefg"][:49]
    engine = _seattle_engine({"ARI": raw_ari_rows})
    qbs = engine.evaluate_qbs()
    assert len(qbs) == 1
    inj_text = qbs[0].tactical_drivers["injuries"]
    assert "49 designated inactives" not in inj_text
    assert "defensive starter availability unverified" in inj_text
    assert "Reserve Player" not in inj_text


def test_te2_excluded_and_defensive_out_used():
    """Verify backup TE2 (Cole Kmet behind starter Colston Loveland) is excluded from TE rankings
    and defensive_out_by_team drives opponent injury counts instead of raw practice-squad inactives.
    """
    engine = MatchupRankingsEngine(
        props=[],
        matchup_scripts=[
            {
                "home_team": "CHI",
                "away_team": "MIN",
                "event_id": "e_chi_min",
                "total": 44.5,
                "home_spread": 2.5,
            }
        ],
        usage_players=[
            {
                "player": "Cole Kmet",
                "team": "CHI",
                "position": "TE",
                "rec_yds_pg": 12.0,
                "targets_pg": 1.75,
                "target_share": 0.0607,
            },
            {
                "player": "Colston Loveland",
                "team": "CHI",
                "position": "TE",
                "rec_yds_pg": 34.0,
                "targets_pg": 4.5,
                "target_share": 0.1462,
            },
        ],
        rosters={"CHI": {"starting_qb": "Caleb Williams"}},
        tapes={
            "CHI": {"qb": "Caleb Williams", "te": "Colston Loveland", "pass_yards": 225.0},
            "MIN": {"opp_pass_yards_allowed": 248.0},
        },
        weather_records=[{"event_id": "e_chi_min", "venue": "outdoor", "wind_mph": 12.0, "precip_prob": 20.0}],
        inactives_by_team={"MIN": [f"Practice Squad {i}" for i in range(50)]},
        defensive_out_by_team={"MIN": [{"player": "Harrison Smith", "pos": "SS", "status": "Out"}]},
        date_str="2026-10-11",
    )

    tes = engine.evaluate_tes()
    te_names = [t.player for t in tes]
    assert "Cole Kmet" not in te_names
    assert "Colston Loveland" in te_names
    loveland = next(t for t in tes if t.player == "Colston Loveland")
    assert "1 (Harrison Smith (SS))" in loveland.tactical_drivers["injuries"]
    assert "50" not in loveland.tactical_drivers["injuries"]


def test_verified_defensive_list_is_separate_deduplicated_and_empty_is_authoritative():
    engine = _seattle_engine({"ARI": ["Unknown Reserve"]})
    engine.tapes["ARI"]["defensive_starters_out"] = ["Wrong Embedded Name"]
    baseline = engine.evaluate_qbs()[0].matchup_proj
    engine.defensive_out_by_team = {"ARI": []}
    assert engine._opp_defensive_inactives("ARI") == []
    assert engine.evaluate_qbs()[0].matchup_proj == baseline
    engine.defensive_out_by_team = {"ARI": ["Defensive Starter Jr.", "Defensive Starter"]}
    assert engine._opp_defensive_inactives("ARI") == ["Defensive Starter Jr."]
    assert engine.evaluate_qbs()[0].matchup_proj > baseline
