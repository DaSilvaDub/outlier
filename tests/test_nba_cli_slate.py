"""Offline CLI wiring for ``slate``: feeds + store in, report and price receipts out."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import outlier_nba.cli as cli
from outlier_nba import data_dirs, team_run
from outlier_nba.ingest import espn, espn_slate, pregame_odds
from outlier_nba.ratings.model import TeamParams
from outlier_scrapers import paths
from tests.nba_synth import synth_history

FIX = Path(__file__).parent / "fixtures" / "nba"
NOW = datetime(2026, 11, 25, 23, 0, tzinfo=UTC)  # an hour before the 19:30 ET fixture tip


def _fixture(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path):
    """No network, no Outlier, a synthetic store, a fast model and a fixed clock."""
    monkeypatch.setattr(
        espn_slate,
        "fetch_scoreboard",
        lambda day: _fixture("espn_slate_scoreboard.json"),
    )
    monkeypatch.setattr(
        espn_slate, "fetch_injuries", lambda: _fixture("espn_slate_injuries.json")
    )
    monkeypatch.setattr(team_run, "load_store_games", lambda store: synth_history())
    monkeypatch.setattr(
        team_run, "load_params", lambda: (TeamParams(lam=20.0, tau=1e6, carry=0.5), "t")
    )
    monkeypatch.setattr(team_run, "load_feed_receipt", lambda cache_root=None: None)
    monkeypatch.setattr(cli, "_utc_now", lambda: NOW)

    def missing_session():
        raise FileNotFoundError("no synthetic Outlier session")

    monkeypatch.setattr(pregame_odds, "_client", missing_session)
    monkeypatch.delenv(data_dirs.DATA_DIR_ENV, raising=False)
    monkeypatch.setenv("NBA_ROOT", str(tmp_path / "no_hub"))  # never read the real Drive hub


def _args(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "slate", "--date", "2026-10-21", "--no-refresh", "--draws", "2000",
        "--out-dir", str(tmp_path / "out"), "--store", str(tmp_path / "s.sqlite3"),
        "--cache-dir", str(tmp_path / "c"), *extra,
    ]  # fmt: skip


def test_slate_writes_the_report_json_and_raw_feeds(tmp_path, capsys) -> None:
    assert cli.main(_args(tmp_path)) == 0
    out = tmp_path / "out"
    names = {p.name for p in out.iterdir()}
    assert names == {
        "NBA_Master_Report_2026-10-21_1800ET.md", "nba_master_2026-10-21_1800ET.json",
        "espn_scoreboard_2026-10-21_1800ET.json", "espn_injuries_2026-10-21_1800ET.json",
        "outlier_injuries_2026-10-21_1800ET.json", "ctg_onoff_impact_2026-10-21_1800ET.json",
        "market_prices_2026-10-21_230000000000UTC.json",
    }  # fmt: skip
    receipt, = out.glob("market_prices_*.json")
    prices = json.loads(receipt.read_text(encoding="utf-8"))
    assert prices["outlier_error"] == "FileNotFoundError"
    [quoted_game] = [g for g in prices["games"].values() if g["espn_prices"]]
    assert quoted_game["selected_source"] == "ESPN"
    summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert summary["games"] == 2 and summary["candidates"] == 6  # only CLE@NYK carries lines
    assert summary["report"].endswith("NBA_Master_Report_2026-10-21_1800ET.md")
    data = json.loads((out / "nba_master_2026-10-21_1800ET.json").read_text(encoding="utf-8"))
    assert data["n_draws"] == 2000 and data["day"] == "2026-10-21"
    text = (out / "NBA_Master_Report_2026-10-21_1800ET.md").read_text(encoding="utf-8")
    assert "## I. Final NBA Slate Verdict" in text and "CLE@NYK" in text
    assert "Player projections (research only)" in text
    assert data["player_projections"]["status"] == "no_eligible_players"


def test_the_in_progress_game_is_projected_but_never_a_candidate(tmp_path) -> None:
    cli.main(_args(tmp_path))
    data = json.loads(
        (tmp_path / "out" / "nba_master_2026-10-21_1800ET.json").read_text(encoding="utf-8")
    )
    assert {g["away"] + "@" + g["home"] for g in data["board"]} == {"CLE@NYK", "MIA@PHI"}
    assert {c["game"] for c in data["candidates"]} == {"CLE@NYK"}


def test_a_blocked_espn_feed_exits_four_and_writes_nothing(tmp_path, monkeypatch, capsys) -> None:
    def blocked(day, fetch=None):
        raise espn.BlockedError("HTTP 429")

    monkeypatch.setattr(espn_slate, "fetch_scoreboard", blocked)
    assert cli.main(_args(tmp_path)) == 4
    assert "blocked" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_an_unusable_team_state_exits_three(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(team_run, "load_store_games", lambda store: [])
    assert cli.main(_args(tmp_path)) == 3
    assert "team_state_unavailable" in capsys.readouterr().out
    assert [p.name for p in (tmp_path / "out").iterdir()] == [
        "market_prices_2026-10-21_230000000000UTC.json"
    ]


def test_a_day_with_no_games_is_a_clean_empty_run(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(espn_slate, "fetch_scoreboard", lambda day: {"events": []})
    assert cli.main(_args(tmp_path)) == 0
    assert "no_games" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_refresh_runs_by_default_and_not_with_no_refresh(tmp_path, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(espn, "refresh_recent", lambda cache, today: calls.append("refresh") or {})
    monkeypatch.setattr(espn, "build_store", lambda cache, db: calls.append("build") or {})
    monkeypatch.setattr(espn, "install_store", lambda src, dst: calls.append("install") or {})
    args = [a for a in _args(tmp_path) if a != "--no-refresh"]
    assert cli.main(args) == 0
    assert calls == ["refresh", "build", "install"]
    calls.clear()
    assert cli.main(_args(tmp_path)) == 0
    assert calls == []


def test_a_default_out_dir_inside_the_repo_is_refused(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv(data_dirs.DATA_DIR_ENV, str(paths.PROJECT_ROOT / "data" / "x"))
    args = [a for a in _args(tmp_path) if a not in ("--out-dir", str(tmp_path / "out"))]
    assert cli.main(args) == 2
    assert "refused" in capsys.readouterr().out


def test_a_rerun_keeps_the_earlier_snapshot_instead_of_overwriting_it(
    tmp_path, monkeypatch
) -> None:
    cli.main(_args(tmp_path))
    monkeypatch.setattr(cli, "_utc_now", lambda: NOW.replace(hour=23, minute=30))  # 18:30 ET
    cli.main(_args(tmp_path))
    names = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert len(names) == 14
    assert any("1800ET" in n for n in names) and any("1830ET" in n for n in names)
    assert len(list((tmp_path / "out").glob("market_prices_*.json"))) == 2


def test_an_empty_injury_feed_rejects_every_candidate(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(espn_slate, "fetch_injuries", lambda: {"injuries": []})
    cli.main(_args(tmp_path))
    path = tmp_path / "out" / "nba_master_2026-10-21_1800ET.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["candidates"] and all(c["units"] == 0 for c in data["candidates"])
    assert all(any("injury feed" in f for f in c["fails"]) for c in data["candidates"])


def test_a_missing_store_names_the_flag_for_the_other_commands_store(
    tmp_path, monkeypatch, capsys
) -> None:
    def missing(store):
        raise team_run.TeamStateError(f"games store not found at {store}; run `backfill`")

    monkeypatch.setattr(team_run, "load_store_games", missing)
    assert cli.main(_args(tmp_path)) == 3
    out = capsys.readouterr().out
    assert "--store" in out and "backfill" in out and "ratings" in out


@pytest.mark.parametrize("bad", ["0", "-5", "999"])
def test_a_nonsensical_draw_count_is_refused_before_any_work(tmp_path, capsys, bad) -> None:
    args = _args(tmp_path)
    args[args.index("--draws") + 1] = bad
    assert cli.main(args) == 2
    assert "--draws" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()  # nothing created, nothing fetched


class _RankedClient:
    """Outlier answering for both teams with a single depth (priority 3) listing."""

    def __init__(self, priority, fail=False):
        self.priority, self.fail = priority, fail

    def fetch_schedule(self, league):
        team = lambda code: {"alias": code, "teamId": f"t-{code}"}  # noqa: E731
        return {"events": [{"home": team("NYK"), "away": team("CLE")}]}

    def fetch_team_injuries(self, league, team_id):
        if self.fail:
            raise RuntimeError("down")
        injury = {"status": "Out", "lastUpdated": "2026-11-25T20:00:00-0500"}
        player = {"firstName": "Some", "lastName": "Body", "priority": self.priority}
        return {"players": [{**player, "injury": injury}]}


def _f10(out):
    data = json.loads(next(out.glob("nba_master_*.json")).read_text(encoding="utf-8"))
    return {any(f.startswith("F10") for f in c["fails"]) for c in data["candidates"]}


def test_outlier_ranked_injuries_replace_espn_and_leave_a_receipt(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pregame_odds, "_client", lambda: _RankedClient(priority=3))
    assert cli.main(_args(tmp_path)) == 0
    out = tmp_path / "out"
    receipt = json.loads(next(out.glob("outlier_injuries_*.json")).read_text(encoding="utf-8"))
    assert receipt["source"] == "outlier_ranked" and receipt["error"] is None
    assert set(receipt["answered"]) == {"CLE", "NYK"}
    assert receipt["players"]["NYK"][0]["priority"] == 3
    assert _f10(out) == {False}  # a depth player no longer blocks either game


def test_a_star_listing_from_outlier_still_blocks(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pregame_odds, "_client", lambda: _RankedClient(priority=1))
    assert cli.main(_args(tmp_path)) == 0
    assert _f10(tmp_path / "out") == {True}


def test_an_outlier_failure_leaves_espn_unranked_listings_in_force(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pregame_odds, "_client", lambda: _RankedClient(priority=3, fail=True))
    assert cli.main(_args(tmp_path)) == 0
    out = tmp_path / "out"
    receipt = json.loads(next(out.glob("outlier_injuries_*.json")).read_text(encoding="utf-8"))
    assert receipt["source"] == "espn_only" and {"CLE", "NYK"} <= set(receipt["failed"])


def test_watch_injuries_detects_scratches_on_the_merged_feed(tmp_path, monkeypatch) -> None:
    """The poll uses the slate's Outlier-over-ESPN feed, not ESPN alone.

    An Outlier-only scratch has to be visible to the watch. An ESPN scratch
    Outlier has cleared must not, or the alert names a player the rebuild treats
    as active.
    """
    from outlier_nba import injury_watch

    captured: dict = {}

    def _capture(day, **kwargs):
        captured["notes"] = kwargs["fetch_injuries_fn"]()
        return injury_watch.WatchResult(day=day, triggered=False, triggers=(), escalations=())

    monkeypatch.setattr(injury_watch, "run_injury_watch", _capture)
    monkeypatch.setattr(
        espn_slate,
        "fetch_scoreboard",
        lambda day: {
            "events": [
                {
                    "id": "1",
                    "date": "2026-12-14T23:00:00Z",
                    "competitions": [
                        {
                            "competitors": [
                                {
                                    "homeAway": "home",
                                    "team": {
                                        "abbreviation": "MIN",
                                        "displayName": "Minnesota Timberwolves",
                                    },
                                },
                                {
                                    "homeAway": "away",
                                    "team": {
                                        "abbreviation": "LAC",
                                        "displayName": "LA Clippers",
                                    },
                                },
                            ]
                        }
                    ],
                }
            ]
        },
    )
    monkeypatch.setattr(
        espn_slate,
        "fetch_injuries",
        lambda: {
            "injuries": [
                {
                    "displayName": "Minnesota Timberwolves",
                    "injuries": [
                        {
                            "athlete": {"displayName": "Espn Star"},
                            "status": "Out",
                            "date": "2026-12-14T17:00:00Z",
                            "shortComment": "ankle",
                        }
                    ],
                }
            ]
        },
    )

    class _Client:
        def fetch_schedule(self, league):
            def team(code):
                return {"alias": code, "teamId": f"t-{code}"}

            return {"events": [{"home": team("MIN"), "away": team("LAC")}]}

        def fetch_team_injuries(self, league, team_id):
            if team_id != "t-MIN":
                return {"players": []}
            return {
                "players": [
                    {
                        "firstName": "Outlier",
                        "lastName": "Star",
                        "priority": 1,
                        "injury": {
                            "status": "Out",
                            "injury": "ankle",
                            "lastUpdated": "2026-12-14T12:00:00-0500",
                        },
                    }
                ]
            }

    monkeypatch.setattr(pregame_odds, "_client", lambda: _Client())
    assert (
        cli.main(
            [
                "watch-injuries",
                "--date",
                "2026-12-14",
                "--no-toast",
                "--draws",
                "2000",
                "--out-dir",
                str(tmp_path / "out"),
                "--store",
                str(tmp_path / "s.sqlite3"),
                "--cache-dir",
                str(tmp_path / "c"),
            ]
        )
        == 0
    )
    prev = {
        "board": [
            {
                "away": "LAC",
                "home": "MIN",
                "started": False,
                "injuries_home": [],
                "injuries_away": [],
            }
        ],
        "player_projections": {
            "rows": [
                {"team": "MIN", "player": "Espn Star", "minutes": 32.0, "pts_mean": 22.0},
                {"team": "MIN", "player": "Outlier Star", "minutes": 32.0, "pts_mean": 22.0},
            ]
        },
    }
    found = {t.player for t in injury_watch.detect_material_scratches(prev, captured["notes"])}
    assert found == {"Outlier Star"}


def test_slate_writes_a_clean_ctg_on_off_shadow_receipt(tmp_path) -> None:
    assert cli.main(_args(tmp_path)) == 0

    receipt = json.loads(next((tmp_path / "out").glob("ctg_onoff_impact_*.json")).read_text("utf-8"))

    assert receipt["source"] == "ctg_onoff_shadow" and "error" not in receipt
    assert receipt["teams"]  # every slate team is listed, each with a number or a reason
    assert all("reason" in t for t in receipt["teams"].values())  # no hub in tests
