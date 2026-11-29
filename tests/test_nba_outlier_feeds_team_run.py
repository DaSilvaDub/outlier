"""NBA team run with the shadow Outlier feeds: priced output unchanged, feeds beside it, never gating."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

from outlier_nba.outlier_feeds import SHADOW_FIELDS
from tests import nba_fixtures as fx
from tests.test_nba_team_run import _run, _rows, games, promo  # noqa: F401  (fixtures)

RUN_FILES = ("team_shadow.csv", "team_run_summary.json", "team_fair_ladders.csv")


def _bundle(tmp_path: Path, result) -> Path:
    return tmp_path / "nba" / "runs" / result.run_id


class _FeedClient(fx.FakeClient):
    def __init__(self, outcome_id: str, event_id: str) -> None:
        super().__init__()
        self._oid, self._eid = outcome_id, event_id

    def fetch_positive_ev(self, **_k: Any) -> dict[str, Any]:
        return {
            "opportunities": [
                {
                    "outcomeId": self._oid,
                    "marketType": "GAMELINE",
                    "vig": 0.05,
                    "deVigOdds": {"american": "+167"},
                    "calculatedEV": {"SHIN": {"ev": 0.02, "kelly": 0.01}},
                    "devigOddsStatistics": {"books": ["PS3838"]},
                }
            ]
        }

    def fetch_arbitrage(self, **_k: Any) -> dict[str, Any]:
        return {"opportunities": [{"percent": 1.5, "bets": [{"outcomeId": self._oid}]}]}

    def fetch_event_insights(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return {
            "insights": [
                {
                    "marketOutcomeId": self._oid,
                    "text": "t",
                    "hitRate": 0.8,
                    "lastN": [True],
                    "splits": [{"splitType": "HOME"}],
                }
            ]
        }

    def fetch_team_injuries(self, league: str, team_id: str) -> dict[str, Any]:
        return {
            "players": [
                {
                    "playerId": "p1",
                    "injury": {"status": "Out", "lastUpdated": "2026-10-21T12:00:00Z"},
                },
                {
                    "playerId": "p2",
                    "injury": {"status": "Questionable", "lastUpdated": "2026-10-21T13:00:00Z"},
                },
            ]
        }

    def fetch_event_matchup(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return {
            "lineups": {
                "home": {"alias": "MIA", "status": "CONFIRMED", "players": []},
                "away": {"alias": "ORL", "status": "PROJECTED", "players": []},
            }
        }


def test_feeds_do_not_change_any_priced_output(tmp_path, games, promo):  # noqa: F811
    base_dir, feed_dir = tmp_path / "a", tmp_path / "b"
    base = _run(base_dir, games, promo)
    row = next(r for r in _rows(base_dir, base) if r["model_prob"])
    with_feeds = _run(
        feed_dir, games, promo, client=_FeedClient(row["outcome_id"], row["event_id"])
    )

    assert base.exit_code == 0 and with_feeds.exit_code == 0
    assert base.run_id == with_feeds.run_id
    for name in RUN_FILES:
        assert (_bundle(base_dir, base) / name).read_bytes() == (
            _bundle(feed_dir, with_feeds) / name
        ).read_bytes(), name


def test_live_run_writes_the_shadow_csv_and_raw_payloads(tmp_path, games, promo):  # noqa: F811
    probe = _run(tmp_path / "a", games, promo)
    row = next(r for r in _rows(tmp_path / "a", probe) if r["model_prob"])
    result = _run(
        tmp_path / "b", games, promo, client=_FeedClient(row["outcome_id"], row["event_id"])
    )

    bundle = _bundle(tmp_path / "b", result)
    rows = list(
        csv.DictReader(io.StringIO((bundle / "team_outlier_shadow.csv").read_text("utf-8")))
    )
    assert list(rows[0]) == list(SHADOW_FIELDS)
    hit = next(r for r in rows if r["outcome_id"] == row["outcome_id"])
    assert hit["ev_shin"] == "0.02" and hit["arb_percent"] == "1.5"
    assert hit["lineup_home_status"] == "CONFIRMED"
    assert len(rows) == len(_rows(tmp_path / "b", result))
    assert (bundle / "raw" / "outlier_ev.json").exists()


def test_feed_receipts_are_optional_and_a_bare_client_never_withholds(tmp_path, games, promo):  # noqa: F811
    result = _run(tmp_path, games, promo)  # fx.FakeClient has no feed methods

    assert result.exit_code == 0 and result.published
    feed = [r for r in result.receipts if r.name.startswith("outlier_")]
    assert feed and all(not r.required for r in feed)
    assert {r.status for r in feed} == {"FAILED"}


def test_fixture_runs_skip_the_feeds(tmp_path, games, promo):  # noqa: F811
    result = _run(tmp_path, games, promo, fixture=True)

    skipped = next(r for r in result.receipts if r.name == "outlier_feeds")
    assert skipped.status == "EMPTY" and not skipped.required
    assert not (_bundle(tmp_path, result) / "team_outlier_shadow.csv").exists()


def test_live_run_carries_outlier_injuries_into_the_shadow_csv(tmp_path, games, promo):  # noqa: F811
    probe = _run(tmp_path / "a", games, promo)
    row = next(r for r in _rows(tmp_path / "a", probe) if r["model_prob"])
    result = _run(
        tmp_path / "b", games, promo, client=_FeedClient(row["outcome_id"], row["event_id"])
    )

    bundle = _bundle(tmp_path / "b", result)
    rows = list(
        csv.DictReader(io.StringIO((bundle / "team_outlier_shadow.csv").read_text("utf-8")))
    )
    hit = next(r for r in rows if r["event_id"] == row["event_id"])
    assert (hit["inj_home_out"], hit["inj_home_uncertain"]) == ("1", "1")
    assert (hit["inj_away_out"], hit["inj_away_uncertain"]) == ("1", "1")
    assert hit["inj_latest_update"] == "2026-10-21T13:00:00Z"
    assert (bundle / "raw" / "outlier_injuries.json").exists()
    injuries = next(r for r in result.receipts if r.name == "outlier_injuries")
    assert injuries.status == "OK" and not injuries.required
