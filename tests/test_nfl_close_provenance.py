"""F13 (#228): close provenance/timing and same-threshold CLV."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from outlier_nfl.enrich_close import enrich_prediction_payload, index_book_close_records
from outlier_nfl.fetch_odds_close import close_timing_status, map_event_odds_to_close_records
from outlier_nfl.settle import PredictionSnap, settle_predictions

KICKOFF = "2026-09-13T17:00:00Z"


def _book(key: str, price: int, stamp: str | None) -> dict:
    mkt: dict = {"key": "player_pass_yds", "outcomes": [
        {"name": "Over", "description": "Patrick Mahomes", "price": price, "point": 250.5}]}
    if stamp:
        mkt["last_update"] = stamp
    return {"key": key, "markets": [mkt]}


def _event(*books: dict, **extra) -> dict:
    return {"id": "oddsapi-bal-kc", "commence_time": KICKOFF, "home_team": "Kansas City Chiefs",
            "away_team": "Baltimore Ravens", "bookmakers": list(books), **extra}


@pytest.mark.parametrize("captured,updated,status", [
    ("2026-09-13T16:55:00Z", "2026-09-13T15:00:00Z", "verified"),  # T-5, 2h-old market
    ("2026-09-13T15:30:00Z", "2026-09-13T15:00:00Z", "early_quote"),  # T-90
    ("2026-09-13T17:05:00Z", "2026-09-13T16:50:00Z", "after_kickoff"),  # captured after
    ("2026-09-13T16:55:00Z", "2026-09-13T17:10:00Z", "after_kickoff"),  # moved after
    (None, "2026-09-13T16:58:00Z", "unknown_timing"),  # no capture: no last_update fallback
    ("2026-09-13T16:55:00", "2026-09-13T16:50:00Z", "unknown_timing"),  # naive capture
    ("2026-09-13T16:55:00Z", None, "verified"),  # no last_update is fine
])
def test_only_a_verified_capture_is_book_close(captured, updated, status):
    [row] = map_event_odds_to_close_records(_event(_book("dk", -110, updated)),
                                            captured_at=captured)
    assert row["close_status"] == status
    assert row["captured_at"] == captured
    assert (row["close_source"] == "book_close") is (status == "verified")
    assert close_timing_status(captured, updated, KICKOFF) == status


def test_a_better_live_price_cannot_outrank_the_verified_close():
    rows = map_event_odds_to_close_records(_event(
        _book("dk", -110, "2026-09-13T16:50:00Z"), _book("fd", 150, "2026-09-13T17:10:00Z")),
        captured_at="2026-09-13T16:55:00Z")
    [row] = rows
    assert (row["bookmaker"], row["close_odds"], row["close_source"]) == ("dk", -110, "book_close")


def test_historical_snapshot_time_is_kept_as_capture_time():
    [row] = map_event_odds_to_close_records(_event(
        _book("dk", -110, "2026-09-13T16:55:00Z"),
        _historical_meta={"timestamp": "2026-09-13T16:58:00Z"}))
    assert row["captured_at"] == "2026-09-13T16:58:00Z"
    assert row["close_status"] == "verified"


PRED = {"player_name": "Patrick Mahomes", "market": "PASS_YDS", "line": 250.5,
        "position": "OVER", "matchup": "BAL @ KC", "event_id": "e1", "best_odds": -110,
        "implied_probability": 52.38}


@pytest.mark.parametrize("source", ["pregame_snapshot_best_odds", "synthetic_moved_close",
                                    "odds_capture", None])
def test_supplied_non_book_source_is_never_attached_as_book_close(source):
    feed = {k: PRED[k] for k in ("player_name", "market", "line", "position", "matchup",
                                 "event_id")}
    feed.update(close_line=250.5, close_odds=-125, close_implied=55.56)
    if source:
        feed["close_source"] = source
    out = enrich_prediction_payload({"records": [dict(PRED)]}, mode="book_close",
                                    attach_model_p="pass",
                                    book_close_index=index_book_close_records([feed]))
    rec = out["records"][0]
    assert rec["close_source"] is None and rec["close_odds"] is None
    assert rec["close_skip_reason"] == "unverified_close_source"
    assert out["close_enrichment"]["n_unverified_close_source"] == 1


def test_synthetic_moved_feed_keeps_its_label(tmp_path: Path):
    from outlier_nfl.close_feed import snapshot_rows_to_moved_close_feed

    path = tmp_path / "p.json"
    path.write_text(json.dumps({"records": [PRED]}), encoding="utf-8")
    assert snapshot_rows_to_moved_close_feed(path)[0]["close_source"] == "synthetic_moved_close"


def _snap(line: float, close_line: float | None, close_implied: float) -> PredictionSnap:
    return PredictionSnap(
        source="t", event_id="e1", event_starts_at="2026-09-13T13:00:00-04:00",
        slate_date="2026-09-13", matchup="BAL @ KC", team="BAL", opponent="KC",
        player_name="Derrick Henry", player_id=None, market="RUSH_YDS", position="OVER",
        line=line, best_odds=-110, implied_probability=52.38, confidence_tier=None,
        calibration_tags=(), close_line=close_line, close_implied=close_implied,
        close_source="book_close")


EVENT = {"provider_event_id": "x", "event_date": "2026-09-13", "away": "BAL", "home": "KC", "away_score": 20, "home_score": 27,
         "players": {"Derrick Henry": {"RUSHING:YDS": 71}}}


def _settle(*snaps: PredictionSnap):
    from outlier_nfl.settle import load_boxscores
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "b.json"
        p.write_text(json.dumps({"events": [EVENT]}), encoding="utf-8")
        return settle_predictions(list(snaps), load_boxscores(p))


def test_moved_line_gives_no_price_clv_and_reports_line_movement():
    report = _settle(_snap(87.5, 187.5, 59.77))
    row = report.rows[0]
    assert row["clv_implied_pts"] is None
    assert row["close_line_move"] == 100.0
    assert report.clv["n"] == 0
    assert report.clv["n_excluded_line_mismatch"] == 1
    assert report.clv["n_line_moved"] == 1 and report.clv["mean_line_move"] == 100.0


def test_close_implied_at_or_below_one_stays_a_percent():
    """0.5455 is 0.5455 percent, the same units as 55.56. A fraction read invents CLV."""
    report = _settle(_snap(65.5, 65.5, 0.5455), _snap(65.5, 65.5, 55.56))
    assert [round(r["clv_implied_pts"], 2) for r in report.rows] == [-51.83, 3.18]


def test_plus_10000_implied_percent_scores_near_one_percent():
    """Stored implied 0.99 is 0.99 percent. Brier must not score that under as 99%."""
    from outlier_nfl.games import american_to_implied_probability

    stored = american_to_implied_probability(10000)
    assert stored == 0.99
    snap = PredictionSnap(
        source="t", event_id="e1", event_starts_at="2026-09-13T13:00:00-04:00",
        slate_date="2026-09-13", matchup="BAL @ KC", team="BAL", opponent="KC",
        player_name="Derrick Henry", player_id=None, market="RUSH_YDS", position="UNDER",
        line=60.5, best_odds=10000, implied_probability=stored, confidence_tier=None,
        calibration_tags=(), model_p=0.70,
    )
    row = _settle(snap).rows[0]
    assert row["result"] == "L"
    assert row["prob"] == pytest.approx(stored / 100.0)
    assert row["model_prob"] == pytest.approx(0.70)
    assert row["brier"] == pytest.approx((stored / 100.0) ** 2)


def test_unchanged_plus_10000_close_has_zero_clv():
    """close_implied is a percent. An unchanged +10000 price is CLV 0."""
    from outlier_nfl.games import american_to_implied_probability

    stored = american_to_implied_probability(10000)
    assert stored == 0.99
    snap = PredictionSnap(
        source="t", event_id="e1", event_starts_at="2026-09-13T13:00:00-04:00",
        slate_date="2026-09-13", matchup="BAL @ KC", team="BAL", opponent="KC",
        player_name="Derrick Henry", player_id=None, market="RUSH_YDS", position="UNDER",
        line=60.5, best_odds=10000, implied_probability=stored, confidence_tier=None,
        calibration_tags=(), close_line=60.5, close_odds=10000, close_implied=stored,
        close_source="book_close",
    )
    report = _settle(snap)
    row = report.rows[0]
    assert row["prob"] == pytest.approx(0.0099)
    assert row["clv_implied_pts"] == pytest.approx(0.0)
    assert report.clv["n"] == 1
    assert report.clv["mean_clv_implied_pts"] == pytest.approx(0.0)


def test_unknown_close_line_gives_no_price_clv():
    report = _settle(_snap(65.5, None, 55.0))
    assert report.rows[0]["clv_implied_pts"] is None
    assert report.clv["n_excluded_close_line_unknown"] == 1


def _feed(**timing) -> dict:
    row = {k: PRED[k] for k in ("player_name", "market", "line", "position", "matchup",
                                "event_id")}
    row.update(close_line=250.5, close_odds=-125, close_implied=55.56,
               close_source="book_close", **timing)
    return row


@pytest.mark.parametrize("timing,attached", [
    ({"captured_at": "2026-09-13T16:55:00Z"}, False),  # timed, no status
    ({"quote_time": "2026-09-13T16:55:00Z", "close_status": "early_quote"}, False),
    ({"captured_at": "2026-09-13T16:55:00Z", "close_status": "verified"}, True),
    ({}, True),  # no timing at all: trusted at its label
])
def test_timed_hand_feed_needs_verified_status(timing, attached):
    out = enrich_prediction_payload({"records": [dict(PRED)]}, mode="book_close",
                                    attach_model_p="pass",
                                    book_close_index=index_book_close_records([_feed(**timing)]))
    rec = out["records"][0]
    assert (rec["close_source"] == "book_close") is attached
    if not attached:
        assert rec["close_skip_reason"] == "unverified_close_source"


def test_untimed_supplied_closes_are_counted_in_the_clv_block():
    import dataclasses

    timed = dataclasses.replace(_snap(65.5, 65.5, 55.56), close_status="verified")
    report = _settle(_snap(65.5, 65.5, 55.56), timed)
    assert report.clv["n_untimed_supplied_close"] == 1


def test_mean_clv_uses_only_verified_book_closes():
    """One real close must not be averaged with copies of the bet.

    Master reports n=5 and mean 0.636 for one +3.18 book close plus four
    ``pregame_snapshot_best_odds`` copies (3.18 / 5).
    """
    import dataclasses

    verified = dataclasses.replace(_snap(65.5, 65.5, 55.56), close_status="verified")
    copies = [
        dataclasses.replace(
            verified,
            close_source="pregame_snapshot_best_odds",
            close_status=None,
            close_implied=52.38,
        )
        for _ in range(4)
    ]
    alone = _settle(verified)
    mixed = _settle(verified, *copies)
    assert mixed.clv["status"] == "ok"
    assert mixed.clv["n"] == 1
    assert mixed.clv["mean_clv_implied_pts"] == pytest.approx(alone.clv["mean_clv_implied_pts"])
    assert mixed.clv["mean_clv_implied_pts"] == pytest.approx(3.18, abs=0.01)
    assert mixed.clv.get("close_sources") == ["book_close"]

    # An untimed book_close is trusted at its label and still enters the mean.
    assert _settle(_snap(65.5, 65.5, 55.56)).clv["n"] == 1


def test_closes_dropped_for_unverified_provenance_are_counted():
    """n=0 must carry its reason: the other exclusion branches each count too.

    Without this counter a slate whose closes are all
    ``pregame_snapshot_best_odds`` reports ``n=0`` beside
    ``excluded_line_mismatch=0 excluded_close_line_unknown=0``, which reads as
    "no closes were supplied" when five same-threshold closes were.
    """
    import dataclasses

    from outlier_nfl.settle import render_markdown

    verified = dataclasses.replace(_snap(65.5, 65.5, 55.56), close_status="verified")
    snapshot_best = [
        dataclasses.replace(
            verified, close_source="pregame_snapshot_best_odds", close_status=None
        )
        for _ in range(4)
    ]
    early_quote = dataclasses.replace(verified, close_status="early_quote")

    report = _settle(*snapshot_best, early_quote)
    assert report.clv["n"] == 0
    assert report.clv["n_excluded_unverified_close"] == 5
    assert report.clv["n_excluded_line_mismatch"] == 0
    assert report.clv["n_excluded_close_line_unknown"] == 0
    assert "excluded_unverified_close=5" in render_markdown(report)

    # A verified book close is counted in the mean, never as an exclusion.
    kept = _settle(verified)
    assert kept.clv["n"] == 1 and kept.clv["n_excluded_unverified_close"] == 0
