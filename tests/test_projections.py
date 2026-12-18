import json
import math
from datetime import datetime, timedelta

import pytest

from outlier_scrapers.projections import (
    _projection_slate_date,
    build_mlb_so_projections,
    empirical_game_total_dispersion,
    export_projections,
    fit_negative_binomial_dispersion,
    mlb_first_inning_run_distribution,
    mlb_game_total_runs_distribution,
    mlb_hits_allowed_distribution,
    mlb_so_projection_record,
    mlb_strikeout_distribution,
    mlb_total_bases_distribution,
    negative_binomial_distribution,
    parse_args,
    project_rows,
    standardized_edge,
    wnba_projection_record,
)


def assert_valid_distribution(distribution):
    assert all(probability >= 0 for probability in distribution.pmf.values())
    assert math.isclose(sum(distribution.pmf.values()) + distribution.tail_mass, 1.0, abs_tol=1e-9)
    assert distribution.mean >= 0
    assert distribution.variance >= 0


def test_negative_binomial_distribution_is_bounded_and_calibrated():
    distribution = negative_binomial_distribution(4.0, 8.0)
    assert_valid_distribution(distribution)
    assert distribution.mean == pytest.approx(4.0, abs=0.01)


def test_over_partition_includes_omitted_upper_tail_mass():
    distribution = negative_binomial_distribution(4.0, 8.0, maximum=4)
    partition = distribution.partition(3.5, "OVER")
    expected = distribution.tail_mass + distribution.pmf[4]
    assert partition["win_prob"] == pytest.approx(expected)
    assert sum(partition.values()) == pytest.approx(1.0)


def test_partition_rejects_line_beyond_truncated_support():
    distribution = negative_binomial_distribution(4.0, 8.0, maximum=4)
    with pytest.raises(ValueError, match="bounded PMF support"):
        distribution.partition(5.5, "OVER")


def test_strikeouts_mix_stochastic_workload():
    distribution = mlb_strikeout_distribution(18.0, 0.27)
    assert_valid_distribution(distribution)
    partition = distribution.partition(5.5, "OVER")
    assert partition["win_prob"] + partition["push_prob"] + partition["loss_prob"] == pytest.approx(
        1.0
    )


def test_hits_allowed_and_first_inning_models_emit_full_partitions():
    assert_valid_distribution(mlb_hits_allowed_distribution(20.0, 0.12))
    assert_valid_distribution(mlb_first_inning_run_distribution(0.42, 0.38))


def test_total_bases_has_zero_hurdle_and_compound_outcomes():
    distribution = mlb_total_bases_distribution(4, 0.65, {1: 0.65, 2: 0.25, 3: 0.05, 4: 0.05})
    assert_valid_distribution(distribution)
    assert distribution.pmf[0] == pytest.approx(0.65**4)
    assert distribution.pmf.get(1, 0.0) > 0


def test_mlb_game_total_runs_distribution_is_bounded_and_calibrated():
    distribution = mlb_game_total_runs_distribution(8.5)
    assert_valid_distribution(distribution)
    assert distribution.mean == pytest.approx(8.5, abs=0.01)


def test_mlb_game_total_runs_distribution_rejects_negative_mean():
    with pytest.raises(ValueError, match="nonnegative"):
        mlb_game_total_runs_distribution(-1.0)


def test_standardized_edge_sign_and_scale():
    distribution = mlb_game_total_runs_distribution(9.0)
    sigma = math.sqrt(distribution.variance)
    over_edge = standardized_edge(distribution, 9.0 - sigma)
    under_edge = standardized_edge(distribution, 9.0 + sigma)
    assert over_edge == pytest.approx(1.0, abs=1e-6)
    assert under_edge == pytest.approx(-1.0, abs=1e-6)


def test_standardized_edge_rejects_zero_variance_distribution():
    degenerate = negative_binomial_distribution(0.0, 8.0)
    with pytest.raises(ValueError, match="variance"):
        standardized_edge(degenerate, 1.0)


def test_fit_negative_binomial_dispersion_matches_known_variance():
    # NB2 with mean=4, dispersion=8 has variance = mean + mean^2/dispersion = 6.0.
    dispersion = fit_negative_binomial_dispersion(4.0, 6.0)
    assert dispersion == pytest.approx(8.0)


def test_fit_negative_binomial_dispersion_none_when_not_overdispersed():
    assert fit_negative_binomial_dispersion(4.0, 4.0) is None
    assert fit_negative_binomial_dispersion(4.0, 3.0) is None
    assert fit_negative_binomial_dispersion(0.0, 6.0) is None


def test_empirical_game_total_dispersion_fits_from_settled_totals():
    # Construct a sample with a known mean/variance by hand.
    totals = [6.0, 8.0, 8.0, 10.0, 8.0, 10.0, 6.0, 8.0]
    result = empirical_game_total_dispersion(totals)
    assert result["n"] == len(totals)
    assert result["mean"] == pytest.approx(sum(totals) / len(totals))
    assert result["variance"] is not None
    if result["variance"] > result["mean"]:
        assert result["dispersion"] is not None
    else:
        assert result["dispersion"] is None


def test_empirical_game_total_dispersion_handles_empty_and_singleton():
    assert empirical_game_total_dispersion([]) == {
        "n": 0,
        "mean": None,
        "variance": None,
        "dispersion": None,
    }
    single = empirical_game_total_dispersion([9.0])
    assert single["n"] == 1
    assert single["mean"] == pytest.approx(9.0)
    assert single["variance"] is None
    assert single["dispersion"] is None


def test_projection_cli_contract():
    args = parse_args(["project", "--sport", "MLB", "--date", "2026-07-14"])
    assert args.command == "project"
    assert args.sport == "MLB"
    assert args.date == "2026-07-14"


def test_explicit_projection_date_does_not_relabel_a_stale_feed():
    with pytest.raises(ValueError, match="do not match projection target_date"):
        _projection_slate_date(
            {},
            [{"sport_context": {"event_starts_at": "2026-08-24T19:10:00-04:00"}}],
            "2026-08-25",
        )


def test_mlb_so_projection_only_emits_for_confirmed_starters():
    row = {
        "sport": "MLB",
        "market_type": "SO",
        "selection": "Jackson Jobe - Strikeouts OVER 4.5",
        "player": "Jackson Jobe",
        "team": "DET",
        "event_id": "g1",
        "market_id": "m1",
        "outcome_id": "o1",
        "line": 4.5,
        "headline_side": "OVER",
    }
    confirmed = [{"team": "DET", "pitcher": "Jackson Jobe", "confirmed": True}]
    record = mlb_so_projection_record(row, confirmed)
    assert record is not None
    assert record["distribution"]["win_prob"] > 0
    assert record["distribution"]["side"] == "OVER"
    assert (
        mlb_so_projection_record(row, [{"team": "DET", "pitcher": "Jackson Jobe", "confirmed": False}])
        is None
    )
    assert (
        mlb_so_projection_record(row, [{"team": "DET", "pitcher": "Tarik Skubal", "confirmed": True}])
        is None
    )
    reliever = {**row, "player": "Robert Stock", "selection": "Robert Stock - Strikeouts OVER 3.5"}
    assert mlb_so_projection_record(reliever, confirmed) is None


def test_mlb_so_projection_does_not_use_another_teams_starter():
    # Fail-closed: Gore pitching for TEX must not attach TEX features to a WSH card.
    row = {
        "sport": "MLB",
        "market_type": "SO",
        "selection": "MacKenzie Gore - Strikeouts OVER 4.5",
        "player": "MacKenzie Gore",
        "team": "WSH",
        "line": 4.5,
        "headline_side": "OVER",
    }
    probable = [
        {
            "team": "TEX",
            "pitcher": "MacKenzie Gore",
            "confirmed": True,
            "projected_bf": 23.6,
            "strikeout_rate": 0.25,
            "feature_source": "mlb_stats_gamelog",
        }
    ]
    assert mlb_so_projection_record(row, probable) is None
    tex_row = {**row, "team": "TEX"}
    assert mlb_so_projection_record(tex_row, probable) is not None


def test_project_rows_returns_auditable_probability_partition():
    projections = project_rows(
        [
            {
                "outcome_id": "k-1",
                "event_id": "game-1",
                "proposition": "PITCHER_STRIKEOUTS",
                "line": 5.5,
                "position": "OVER",
                "projection_features": {"projected_bf": 19, "strikeout_rate": 0.28},
            }
        ],
        "MLB",
    )
    assert projections[0]["status"] == "eligible"
    distribution = projections[0]["distribution"]
    assert distribution["win_prob"] + distribution["push_prob"] + distribution[
        "loss_prob"
    ] == pytest.approx(1.0)


def test_first_inning_yes_no_sides_map_to_over_under_partition():
    projection = project_rows(
        [
            {
                "outcome_id": "yrfi-1",
                "event_id": "game-1",
                "market_id": "first-inning",
                "proposition": "FIRST_INNING_RUN",
                "line": 0.5,
                "position": "YES",
                "projection_features": {"home_run_mean": 0.4, "away_run_mean": 0.35},
            }
        ],
        "MLB",
    )[0]
    assert projection["side"] == "YES"
    assert projection["distribution"]["side"] == "OVER"
    assert projection["distribution"]["push_prob"] == 0.0


def test_build_mlb_so_projections_only_keeps_eligible_rows():
    confirmed = [{"team": "DET", "pitcher": "Jackson Jobe", "confirmed": True}]
    props_rows = [
        {
            "sport": "MLB",
            "market_type": "SO",
            "player": "Jackson Jobe",
            "team": "DET",
            "event_id": "g1",
            "market_id": "m1",
            "outcome_id": "o1",
            "line": 4.5,
            "position": "OVER",
        },
        {
            "sport": "MLB",
            "market_type": "SO",
            "player": "Not A Starter",
            "event_id": "g2",
            "market_id": "m2",
            "outcome_id": "o2",
            "line": 3.5,
            "position": "UNDER",
        },
    ]
    records = build_mlb_so_projections(props_rows, confirmed)
    assert len(records) == 1
    assert records[0]["row_id"] == "o1"
    assert records[0]["status"] == "eligible"


def test_export_projections_skips_leagues_without_a_projection_model():
    status = export_projections("NHL")
    assert status == {
        "status": "skipped",
        "reason": "no independent projection model for NHL",
        "record_count": 0,
    }


def test_export_projections_missing_props_file_returns_error(tmp_path, monkeypatch):
    from outlier_scrapers.paths import LeaguePaths

    fake_paths = LeaguePaths(
        league="MLB",
        root=tmp_path,
        raw=tmp_path / "raw",
        normalized=tmp_path / "normalized",
        reports=tmp_path / "reports",
    )
    monkeypatch.setattr("outlier_scrapers.paths.league_paths", lambda league: fake_paths)

    status = export_projections("MLB")
    assert status["status"] == "error"
    assert status["record_count"] == 0


def test_export_projections_writes_normalized_projections_file(tmp_path, monkeypatch):
    from outlier_scrapers.paths import LeaguePaths

    fake_paths = LeaguePaths(
        league="MLB",
        root=tmp_path,
        raw=tmp_path / "raw",
        normalized=tmp_path / "normalized",
        reports=tmp_path / "reports",
    )
    fake_paths.normalized.mkdir(parents=True, exist_ok=True)
    fake_paths.props_normalized_latest().write_text(
        json.dumps(
            {
                "records": [
                    {
                        "sport": "MLB",
                        "market_type": "SO",
                        "player": "Jackson Jobe",
                        "team": "DET",
                        "event_id": "g1",
                        "market_id": "m1",
                        "outcome_id": "o1",
                        "line": 4.5,
                        "position": "OVER",
                    },
                    {
                        "sport": "MLB",
                        "market_type": "SO",
                        "player": "Not Confirmed",
                        "event_id": "g2",
                        "market_id": "m2",
                        "outcome_id": "o2",
                        "line": 3.5,
                        "position": "UNDER",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("outlier_scrapers.paths.league_paths", lambda league: fake_paths)
    monkeypatch.setattr(
        "outlier_scrapers.probable_pitchers.load_probable_pitcher_lookup",
        lambda league: [{"team": "DET", "pitcher": "Jackson Jobe", "confirmed": True}],
    )

    status = export_projections("MLB", target_date="2026-08-25")
    assert status == {"status": "ok", "record_count": 1}
    assert fake_paths.projections_latest().exists()
    written = json.loads(fake_paths.projections_latest().read_text(encoding="utf-8"))
    assert written["sport"] == "MLB"
    assert written["date"] == "2026-08-25"
    assert len(written["projections"]) == 1
    assert written["projections"][0]["row_id"] == "o1"


def test_non_mlb_shadow_rows_preserve_input_cardinality_and_identity():
    rows = [
        {"outcome_id": "w1", "event_id": "g1", "market_id": "m1"},
        {"outcome_id": "w2", "event_id": "g1", "market_id": "m2"},
    ]
    projections = project_rows(rows, "WNBA")
    assert len(projections) == len(rows)
    assert [projection["row_id"] for projection in projections] == ["w1", "w2"]
    assert {projection["status"] for projection in projections} == {"shadow_only"}


def test_export_projections_writes_multimarket_wnba_artifact(tmp_path, monkeypatch):
    """WNBA gets its own <sport>_projections_latest.json, not an inline-only path."""

    from outlier_scrapers.paths import LeaguePaths
    from outlier_scrapers.projections import export_projections

    fake_paths = LeaguePaths(
        league="WNBA",
        root=tmp_path,
        raw=tmp_path / "raw",
        normalized=tmp_path / "normalized",
        reports=tmp_path / "reports",
    )
    fake_paths.normalized.mkdir(parents=True, exist_ok=True)
    fake_paths.props_normalized_latest().write_text(
        json.dumps(
            {
                "records": [
                    {
                        "sport": "WNBA",
                        "market_type": "PTS",
                        "player": "Napheesa Collier",
                        "event_id": "g1",
                        "market_id": "m1",
                        "outcome_id": "o1",
                        "line": 19.5,
                        "position": "OVER",
                        "as_of": "2026-08-24T12:00:00-04:00",
                        "sport_context": {"event_starts_at": "2026-08-25T00:30:00-04:00"},
                    },
                    {
                        "sport": "WNBA",
                        "market_type": "REB",
                        "player": "Napheesa Collier",
                        "event_id": "g1",
                        "market_id": "m2",
                        "outcome_id": "o2",
                        "line": 8.5,
                        "position": "OVER",
                        "sport_context": {"event_starts_at": "2026-08-25T00:30:00-04:00"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("outlier_scrapers.paths.league_paths", lambda league: fake_paths)
    monkeypatch.setattr(
        "outlier_scrapers.projections.get_wnba_player_features",
        lambda name, season, fetch_json=None, cache=None: {
            "projected_minutes": 32.0,
            "points_per_minute": 0.62,
            "rebounds_per_minute": 0.25,
            "assists_per_minute": 0.15,
        },
    )

    status = export_projections("WNBA")
    assert status == {"status": "ok", "record_count": 2}
    written = json.loads(fake_paths.projections_latest().read_text(encoding="utf-8"))
    assert written["sport"] == "WNBA"
    assert written["date"] == "2026-08-25"
    assert [record["row_id"] for record in written["projections"]] == ["o1", "o2"]
    assert written["projections"][0]["feature_snapshot_hash"] == "wnba-gamelog-stat-rates-v2"
    assert written["coverage"] == {
        "mode": "audit_only",
        "supported_opportunities": 2,
        "projected_opportunities": 2,
        "by_market": {
            "PTS": {"opportunities": 1, "projected": 1},
            "REB": {"opportunities": 1, "projected": 1},
            "AST": {"opportunities": 0, "projected": 0},
            "PR": {"opportunities": 0, "projected": 0},
            "PA": {"opportunities": 0, "projected": 0},
            "RA": {"opportunities": 0, "projected": 0},
            "PRA": {"opportunities": 0, "projected": 0},
        },
    }


def test_export_projections_requires_unambiguous_slate_date(tmp_path, monkeypatch):
    from outlier_scrapers.paths import LeaguePaths

    fake_paths = LeaguePaths(
        league="MLB",
        root=tmp_path,
        raw=tmp_path / "raw",
        normalized=tmp_path / "normalized",
        reports=tmp_path / "reports",
    )
    fake_paths.normalized.mkdir(parents=True, exist_ok=True)
    fake_paths.props_normalized_latest().write_text(
        json.dumps(
            {
                "records": [
                    {
                        "sport": "MLB",
                        "market_type": "SO",
                        "player": "Jackson Jobe",
                        "team": "DET",
                        "event_id": "g1",
                        "market_id": "m1",
                        "outcome_id": "o1",
                        "line": 4.5,
                        "position": "OVER",
                        "sport_context": {"event_starts_at": "2026-08-25T19:10:00-04:00"},
                    },
                    {
                        "sport": "MLB",
                        "market_type": "SO",
                        "player": "Tarik Skubal",
                        "team": "SEA",
                        "event_id": "g2",
                        "market_id": "m2",
                        "outcome_id": "o2",
                        "line": 5.5,
                        "position": "OVER",
                        "sport_context": {"event_starts_at": "2026-08-26T19:10:00-04:00"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("outlier_scrapers.paths.league_paths", lambda league: fake_paths)
    monkeypatch.setattr(
        "outlier_scrapers.probable_pitchers.load_probable_pitcher_lookup",
        lambda league: [
            {"team": "DET", "pitcher": "Jackson Jobe", "confirmed": True},
            {"team": "SEA", "pitcher": "Tarik Skubal", "confirmed": True},
        ],
    )

    status = export_projections("MLB")
    assert status["status"] == "error"
    assert "projection slate date is not safely derivable" in status["reason"]


def test_export_projections_filters_mixed_feed_to_explicit_target_date(tmp_path, monkeypatch):
    from outlier_scrapers.paths import LeaguePaths
    from outlier_scrapers.projections import export_projections

    fake_paths = LeaguePaths(
        league="MLB",
        root=tmp_path,
        raw=tmp_path / "raw",
        normalized=tmp_path / "normalized",
        reports=tmp_path / "reports",
    )
    fake_paths.normalized.mkdir(parents=True, exist_ok=True)
    fake_paths.props_normalized_latest().write_text(
        json.dumps(
            {
                "date": "2026-08-26",
                "records": [
                    {
                        "sport": "MLB",
                        "market_type": "SO",
                        "player": "Jackson Jobe",
                        "team": "DET",
                        "event_id": "g1",
                        "market_id": "m1",
                        "outcome_id": "o1",
                        "line": 4.5,
                        "position": "OVER",
                        "sport_context": {"event_starts_at": "2026-08-25T19:10:00-04:00"},
                    },
                    {
                        "sport": "MLB",
                        "market_type": "SO",
                        "player": "Tarik Skubal",
                        "team": "SEA",
                        "event_id": "g2",
                        "market_id": "m2",
                        "outcome_id": "o2",
                        "line": 5.5,
                        "position": "OVER",
                        "sport_context": {"event_starts_at": "2026-08-26T19:10:00-04:00"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("outlier_scrapers.paths.league_paths", lambda league: fake_paths)
    monkeypatch.setattr(
        "outlier_scrapers.probable_pitchers.load_probable_pitcher_lookup",
        lambda league: [
            {"team": "DET", "pitcher": "Jackson Jobe", "confirmed": True},
            {"team": "SEA", "pitcher": "Tarik Skubal", "confirmed": True},
        ],
    )

    status = export_projections("MLB", target_date="2026-08-26")
    assert status["status"] == "ok"
    written = json.loads(fake_paths.projections_latest().read_text(encoding="utf-8"))
    assert written["date"] == "2026-08-26"
    assert "o1" not in [record.get("row_id") for record in written["projections"]]


def test_wnba_projection_build_fetches_once_per_player_and_skips_unsupported_markets(
    monkeypatch,
):
    """Caching is per player, not per outcome, across supported market families."""

    import outlier_scrapers.projections as projections_module
    from outlier_scrapers.projections import build_wnba_projections

    resolved: list[str] = []
    gamelogs: list[str] = []

    def fake_resolve(player_name, *, fetch_json=None):
        resolved.append(player_name)
        return f"id-{player_name}"

    def fake_gamelog(athlete_id, *, season, fetch_json=None):
        gamelogs.append(str(athlete_id))
        return [30.0, 31.0, 29.0], {
            "points": [18.0, 20.0, 16.0],
            "rebounds": [8.0, 7.0, 9.0],
            "assists": [5.0, 6.0, 4.0],
        }

    monkeypatch.setattr(projections_module, "resolve_wnba_athlete_id", fake_resolve)
    monkeypatch.setattr(projections_module, "fetch_wnba_athlete_gamelog", fake_gamelog)

    rows = (
        [
            {
                "sport": "WNBA",
                "market_type": "PTS",
                "player": "A Player" if index < 4 else "B Player",
                "outcome_id": f"o{index}",
                "line": 15.5,
                "position": "OVER" if index % 2 else "UNDER",
            }
            for index in range(6)
        ]
        + [
            {
                "sport": "WNBA",
                "market_type": "AST",
                "player": "C Player",
                "outcome_id": "o9",
                "line": 4.5,
                "position": "OVER",
            }
        ]
        + [
            {
                "sport": "WNBA",
                "market_type": "BLK",
                "player": "D Player",
                "outcome_id": "o10",
                "line": 1.5,
                "position": "OVER",
            }
        ]
    )
    records = build_wnba_projections(rows, season=2026)

    assert len(records) == 7
    assert {record["sport"] for record in records} == {"WNBA"}
    assert {record["market"] for record in records} == {"PTS", "AST"}
    # Seven supported rows, three distinct players: one resolution and one
    # gamelog fetch each. The unsupported BLK row never reaches the model.
    assert len(resolved) == 3
    assert len(gamelogs) == 3
    assert "D Player" not in resolved


def test_wnba_combination_projection_sums_component_rates_but_stays_audit_only():
    from outlier_scrapers.projections import (
        independent_projection_eligible,
        wnba_projection_record,
    )

    features = {
        "projected_minutes": 30.0,
        "points_per_minute": 0.5,
        "rebounds_per_minute": 0.2,
        "assists_per_minute": 0.1,
    }
    base = {
        "sport": "WNBA",
        "player": "A Player",
        "event_id": "g1",
        "line": 20.5,
        "position": "OVER",
    }

    record = wnba_projection_record(
        {**base, "market": "PRA", "market_id": "m1", "outcome_id": "o1"},
        features=features,
    )

    assert record is not None
    assert record["market"] == "PRA"
    assert record["distribution"]["mean"] == pytest.approx(24.0)
    assert independent_projection_eligible(record) is False


def test_wnba_feature_rates_preserve_game_alignment_when_minutes_are_invalid():
    from outlier_scrapers.projections import compute_wnba_player_features

    features = compute_wnba_player_features(
        [50.0, 30.0, 20.0, 10.0],
        min_games=3,
        recent_stats={
            "points": [100.0, 15.0, 10.0, 5.0],
            "rebounds": [99.0, 6.0, 4.0, 2.0],
            "assists": [98.0, 3.0, 2.0, 1.0],
        },
    )

    assert features is not None
    assert features["projected_minutes"] == pytest.approx(20.0)
    assert features["points_per_minute"] == pytest.approx(30.0 / 60.0)
    assert features["rebounds_per_minute"] == pytest.approx(12.0 / 60.0)
    assert features["assists_per_minute"] == pytest.approx(6.0 / 60.0)


def test_wnba_gamelog_parser_reads_points_rebounds_and_assists_aliases():
    from outlier_scrapers.projections import fetch_wnba_athlete_gamelog

    payload = {
        "names": ["minutes", "PTS", "totalRebounds", "AST"],
        "seasonTypes": [
            {
                "categories": [
                    {
                        "events": [
                            {"stats": ["31", "20", "9", "6"]},
                            {"stats": ["29", "18", "7", "5"]},
                        ]
                    }
                ]
            }
        ],
    }

    minutes, stats = fetch_wnba_athlete_gamelog("123", season=2026, fetch_json=lambda url: payload)

    assert minutes == [31.0, 29.0]
    assert stats == {
        "points": [20.0, 18.0],
        "rebounds": [9.0, 7.0],
        "assists": [6.0, 5.0],
    }


def _props_file(tmp_path, monkeypatch, *, generated_at: str, slate_date: str):
    from outlier_scrapers.paths import LeaguePaths

    fake_paths = LeaguePaths(
        league="WNBA",
        root=tmp_path,
        raw=tmp_path / "raw",
        normalized=tmp_path / "normalized",
        reports=tmp_path / "reports",
    )
    fake_paths.ensure()
    payload = {
        "generated_at": generated_at,
        "league": "WNBA",
        "record_count": 1,
        "records": [
            {
                "league": "WNBA",
                "event_id": "e1",
                "player": "Someone",
                "market": "PTS",
                "line": "10.5",
                "event_starts_at": f"{slate_date}T23:00:00+00:00",
            }
        ],
    }
    fake_paths.props_normalized_latest().write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr("outlier_scrapers.paths.league_paths", lambda league: fake_paths)
    return fake_paths


def test_export_projections_skips_a_current_feed_with_no_slate_on_the_target_date(
    tmp_path, monkeypatch
):
    """No games today is not a failure.

    The WNBA feed refreshes fine out of season and carries only future
    playoff dates. Treating that as an error aborts the whole refresh DAG and
    blocks the MLB pack, which is what happened on 2026-09-01.
    """
    now = datetime.now().astimezone()
    fake_paths = _props_file(
        tmp_path,
        monkeypatch,
        generated_at=now.isoformat(),
        slate_date=(now.date() + timedelta(days=16)).isoformat(),
    )

    status = export_projections("WNBA", target_date=now.date().isoformat())

    assert status["status"] == "skipped"
    assert status["record_count"] == 0
    assert "slate" in status["reason"]
    written = json.loads(fake_paths.projections_latest().read_text(encoding="utf-8"))
    assert written["date"] == now.date().isoformat()
    assert written["projections"] == []


def test_export_projections_still_errors_when_the_props_feed_is_stale(tmp_path, monkeypatch):
    """The stale-feed guard is the thing that catches a broken producer."""
    now = datetime.now().astimezone()
    _props_file(
        tmp_path,
        monkeypatch,
        generated_at=(now - timedelta(hours=30)).isoformat(),
        slate_date=(now.date() - timedelta(days=1)).isoformat(),
    )

    status = export_projections("WNBA", target_date=now.date().isoformat())

    assert status["status"] == "error"
    assert status["record_count"] == 0


def test_wnba_playoff_minutes_expansion_in_projections():
    regular_row = {
        "sport": "WNBA",
        "market_type": "PTS",
        "line": 19.5,
        "selection": "Paige Bueckers - Points OVER 19.5",
        "_event_starts_at": "2026-07-15T19:00:00Z",
    }
    playoff_row = {
        "sport": "WNBA",
        "market_type": "PTS",
        "line": 19.5,
        "selection": "Paige Bueckers - Points OVER 19.5",
        "_event_starts_at": "2026-09-27T20:00:00Z",
    }
    features = {
        "projected_minutes": 32.0,
        "points_per_minute": 0.65,
    }
    reg_rec = wnba_projection_record(regular_row, features=features)
    playoff_rec = wnba_projection_record(playoff_row, features=features)

    assert reg_rec is not None
    assert playoff_rec is not None
    # Regular season: 32.0 min * 0.65 ppm = 20.8 mean
    assert reg_rec["distribution"]["mean"] == pytest.approx(32.0 * 0.65, abs=0.1)
    # Postseason expansion (+10% on minutes -> 35.2 min): 35.2 * 0.65 = 22.88 mean
    assert playoff_rec["distribution"]["mean"] > reg_rec["distribution"]["mean"]
    assert playoff_rec["distribution"]["mean"] == pytest.approx(35.2 * 0.65, abs=0.1)


def test_wnba_regular_season_row_repriced_in_the_postseason_window_is_not_playoffs():
    """as_of is the run clock: a July game repriced in October is still regular season."""
    row = {
        "sport": "WNBA",
        "market_type": "PTS",
        "line": 19.5,
        "selection": "Paige Bueckers - Points OVER 19.5",
        "_event_starts_at": "2026-07-15T19:00:00Z",
        "as_of": "2026-10-28T13:00:00Z",
    }
    features = {
        "projected_minutes": 32.0,
        "points_per_minute": 0.65,
    }
    record = wnba_projection_record(row, features=features)

    assert record is not None
    # 32.0 min * 0.65 ppm, with no +10% postseason expansion from the run clock.
    assert record["distribution"]["mean"] == pytest.approx(32.0 * 0.65, abs=0.1)


def test_wnba_row_without_a_game_date_is_not_playoffs():
    """as_of is the run clock. No game date means no playoff minutes expansion."""
    row = {
        "sport": "WNBA",
        "market_type": "PTS",
        "line": 19.5,
        "selection": "Paige Bueckers - Points OVER 19.5",
        "as_of": "2026-10-28T13:00:00Z",
    }
    features = {
        "projected_minutes": 32.0,
        "points_per_minute": 0.65,
    }
    record = wnba_projection_record(row, features=features)

    assert record is not None
    # 32.0 min * 0.65 ppm. October as_of alone must not add the +10% expansion.
    assert record["distribution"]["mean"] == pytest.approx(32.0 * 0.65, abs=0.1)


def test_wnba_august_game_date_with_october_as_of_is_not_playoffs():
    """An August game_date stays regular season when the run clock is October."""
    row = {
        "sport": "WNBA",
        "market_type": "PTS",
        "line": 19.5,
        "selection": "Paige Bueckers - Points OVER 19.5",
        "game_date": "2026-08-20",
        "as_of": "2026-10-28T13:00:00Z",
    }
    features = {
        "projected_minutes": 32.0,
        "points_per_minute": 0.65,
    }
    record = wnba_projection_record(row, features=features)

    assert record is not None
    assert record["distribution"]["mean"] == pytest.approx(32.0 * 0.65, abs=0.1)


def test_wnba_postgame_rebound_vacuum_multiplier():
    """Starting centers logging >=32 projected minutes in playoffs get a 1.22x rebound rate boost."""
    playoff_row_c = {
        "sport": "WNBA",
        "market_type": "REB",
        "line": 9.5,
        "selection": "Angel Reese - Rebounds OVER 9.5",
        "_event_starts_at": "2026-10-25T20:00:00Z",
        "player_position": "C",
    }
    playoff_row_g = {
        "sport": "WNBA",
        "market_type": "REB",
        "line": 4.5,
        "selection": "Jordin Canada - Rebounds OVER 4.5",
        "_event_starts_at": "2026-10-25T20:00:00Z",
        "player_position": "G",
    }
    features = {
        "projected_minutes": 32.0,
        "rebounds_per_minute": 0.35,
    }
    rec_c = wnba_projection_record(playoff_row_c, features=features)
    rec_g = wnba_projection_record(playoff_row_g, features=features)

    assert rec_c is not None
    assert rec_g is not None
    assert rec_c["distribution"]["mean"] == pytest.approx(35.2 * (0.35 * 1.22), abs=0.1)
    assert rec_g["distribution"]["mean"] == pytest.approx(35.2 * 0.35, abs=0.1)


def test_wnba_postgame_shooting_impairment_discount():
    """Perimeter players with hand/wrist/finger injury flags receive a 15% discount on PTS/3PTS."""
    healthy_row = {
        "sport": "WNBA",
        "market_type": "PTS",
        "player": "Allisha Gray",
        "line": 15.5,
        "selection": "Allisha Gray - Points OVER 15.5",
        "_event_starts_at": "2026-10-25T20:00:00Z",
        "injury_flags": "",
    }
    injured_row = {
        "sport": "WNBA",
        "market_type": "PTS",
        "player": "Allisha Gray",
        "line": 15.5,
        "selection": "Allisha Gray - Points OVER 15.5",
        "_event_starts_at": "2026-10-25T20:00:00Z",
        "injury_flags": "Allisha Gray (finger injury, questionable)",
    }
    features = {
        "projected_minutes": 30.0,
        "points_per_minute": 0.60,
    }
    rec_healthy = wnba_projection_record(healthy_row, features=features)
    rec_injured = wnba_projection_record(injured_row, features=features)

    assert rec_healthy is not None
    assert rec_injured is not None
    assert rec_injured["distribution"]["mean"] == pytest.approx(rec_healthy["distribution"]["mean"] * 0.85, abs=0.1)


def _wnba_pts_mean(injury_flags: str) -> float:
    """Projected PTS mean for one player under an event-level injury report."""
    record = wnba_projection_record(
        {
            "sport": "WNBA",
            "market_type": "PTS",
            "player": "Allisha Gray",
            "line": 15.5,
            "selection": "Allisha Gray - Points OVER 15.5",
            "_event_starts_at": "2026-10-25T20:00:00Z",
            "injury_flags": injury_flags,
        },
        features={"projected_minutes": 30.0, "points_per_minute": 0.60},
    )
    assert record is not None
    return float(record["distribution"]["mean"])


def test_wnba_shooting_impairment_ignores_another_players_injury():
    """injury_flags covers both teams; only this player's own entry may discount."""
    healthy = _wnba_pts_mean("")
    own_hand = _wnba_pts_mean("ATL: Allisha Gray (Questionable; Right Finger Sprain)")
    assert own_hand == pytest.approx(healthy * 0.85, abs=0.01)

    # Her own note is an ankle; the wrist belongs to a teammate in the same report.
    teammate_wrist = _wnba_pts_mean(
        "ATL: Allisha Gray (Questionable; Left Ankle Sprain) | "
        "ATL: Rhyne Howard (Out; Right Wrist Fracture)"
    )
    assert teammate_wrist == pytest.approx(healthy, abs=0.01)

    opponent_wrist = _wnba_pts_mean("MIN: Napheesa Collier (Out; Right Wrist Fracture)")
    assert opponent_wrist == pytest.approx(healthy, abs=0.01)


def test_wnba_shooting_impairment_ignores_hand_inside_other_words():
    """Prose such as "shorthanded" or "left-handed" is not a hand injury."""
    healthy = _wnba_pts_mean("")
    prose = _wnba_pts_mean(
        "ATL: Allisha Gray (Questionable; Left Ankle Sprain): Atlanta is shorthanded"
    )
    assert prose == pytest.approx(healthy, abs=0.01)
    assert _wnba_pts_mean(
        "ATL: Allisha Gray (Out; Left-Handed Shooting Hand Contusion)"
    ) == pytest.approx(healthy * 0.85, abs=0.01)


def test_wnba_shooting_impairment_matches_whole_name_tokens():
    """A short name must not match another player by raw substring ("Li" in "Lil Smith")."""
    healthy = _wnba_pts_mean("")

    def mean_for(player: str, injury_flags: str) -> float:
        record = wnba_projection_record(
            {
                "sport": "WNBA",
                "market_type": "PTS",
                "player": player,
                "line": 15.5,
                "selection": f"{player} - Points OVER 15.5",
                "_event_starts_at": "2026-10-25T20:00:00Z",
                "injury_flags": injury_flags,
            },
            features={"projected_minutes": 30.0, "points_per_minute": 0.60},
        )
        assert record is not None
        return float(record["distribution"]["mean"])

    # "Li" is a substring of "Lil Smith" but is not that player.
    assert mean_for("Li", "ATL: Lil Smith (Out; Right Wrist Fracture)") == pytest.approx(
        healthy, abs=0.01
    )
    # A report that lists only the surname is still this player.
    assert mean_for(
        "Allisha Gray", "ATL: Gray (Questionable; Right Finger Sprain)"
    ) == pytest.approx(healthy * 0.85, abs=0.01)


def _wnba_pts_prop_rows(players: list[str], injury_flags: str) -> list[dict[str, object]]:
    return [
        {
            "sport": "WNBA",
            "market_type": "PTS",
            "player": player,
            "outcome_id": f"o{index}",
            "event_id": "g1",
            "line": 15.5,
            "position": "OVER",
            "injury_flags": injury_flags,
            "_event_starts_at": "2026-07-25T20:00:00Z",
        }
        for index, player in enumerate(players)
    ]


def test_wnba_shared_surname_injury_does_not_take_the_shooting_discount(monkeypatch):
    """A one-token injury name is not a hand injury for every player with that surname.

    "Gray (Right Hand Contusion)" must not apply the 0.85 PTS discount to both
    Chelsea Gray and Allisha Gray. It still applies when only one slate player
    has the surname.
    """
    import outlier_scrapers.projections as projections_module
    from outlier_scrapers.projections import build_wnba_projections

    monkeypatch.setattr(
        projections_module,
        "get_wnba_player_features",
        lambda *args, **kwargs: {"projected_minutes": 30.0, "points_per_minute": 0.60},
    )
    flags = "LVA: Gray (Questionable; Right Hand Contusion)"
    healthy = 30.0 * 0.60

    both = build_wnba_projections(
        _wnba_pts_prop_rows(["Chelsea Gray", "Allisha Gray"], flags),
        season=2026,
    )
    assert [record["row_id"] for record in both] == ["o0", "o1"]
    for record in both:
        assert record["distribution"]["mean"] == pytest.approx(healthy, abs=0.01)

    only = build_wnba_projections(
        _wnba_pts_prop_rows(["Allisha Gray"], flags),
        season=2026,
    )
    assert only[0]["distribution"]["mean"] == pytest.approx(healthy * 0.85, abs=0.01)

    # A full name still discounts only that player when another Gray is on the slate.
    named = build_wnba_projections(
        _wnba_pts_prop_rows(
            ["Chelsea Gray", "Allisha Gray"],
            "LVA: Chelsea Gray (Questionable; Right Hand Contusion)",
        ),
        season=2026,
    )
    assert named[0]["distribution"]["mean"] == pytest.approx(healthy * 0.85, abs=0.01)
    assert named[1]["distribution"]["mean"] == pytest.approx(healthy, abs=0.01)
