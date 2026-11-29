"""Live NFL runs with the shadow Outlier feeds: published as usual, feeds staged, never gating."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts import nfl_snapshot_diff as snap
from tests.test_nfl_outlier_feeds import ARB, EV, INSIGHTS, MATCHUP, POPULAR
from tests.test_nfl_stage_gates import FIXTURES_DIR, PREGAME, _receipt, _run

FEED_RECEIPTS = ("outlier_popular", "outlier_ev", "outlier_arbitrage",
                 "outlier_insights", "outlier_matchup")


class _FeedClient(snap.FrozenOutlierClient):
    def fetch_popular_bets(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return POPULAR

    def fetch_positive_ev(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return EV

    def fetch_arbitrage(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return ARB

    def fetch_event_insights(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return INSIGHTS

    def fetch_event_matchup(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return MATCHUP


class _BrokenFeedClient(_FeedClient):
    def fetch_popular_bets(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("popular is down")


def test_live_run_with_feeds_publishes_stages_raw_and_records_the_audit(tmp_path: Path):
    run = _run(tmp_path, _FeedClient(FIXTURES_DIR), clock=PREGAME)

    assert run["status"] == "OK" and run["publication"] == "published"
    for name in FEED_RECEIPTS:
        receipt = _receipt(run, name)
        assert receipt["required"] is False and receipt["status"] in ("OK", "EMPTY")
    bundle = Path(run["run_dir"])
    assert json.loads((bundle / "raw" / "outlier_popular.json").read_text()) == POPULAR
    card = json.loads((bundle / "nfl_best_bets.json").read_text())
    assert card["audit"]["outlier_feeds"]["loaded"] is True
    assert card["audit"]["outlier_feeds"]["rows"]["popular"] == 2


def test_a_broken_feed_never_changes_status_or_publication(tmp_path: Path):
    run = _run(tmp_path, _BrokenFeedClient(FIXTURES_DIR), clock=PREGAME)

    assert run["status"] == "OK" and run["publication"] == "published"
    popular = _receipt(run, "outlier_popular")
    assert popular["status"] == "FAILED" and popular["required"] is False
    assert not (Path(run["run_dir"]) / "raw" / "outlier_popular.json").exists()


def test_offline_fixture_runs_do_not_call_the_feeds(tmp_path: Path):
    client = _FeedClient(FIXTURES_DIR)
    calls: list[str] = []
    client.fetch_popular_bets = lambda *a, **k: calls.append("popular") or POPULAR  # type: ignore[method-assign]

    run = _run(tmp_path, client, clock=PREGAME, offline_fixtures_dir=FIXTURES_DIR)

    assert calls == []
    assert not any(r["name"].startswith("outlier_") for r in run["stage_receipts"])
