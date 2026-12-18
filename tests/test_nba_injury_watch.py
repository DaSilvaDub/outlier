from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from outlier_nba import injury_watch, slate_render
from outlier_nba.ingest.espn_slate import InjuryNote
from outlier_nba.slate_report import GameProjection, Portfolio, SlateConfig, SlateResult


def _live_projection(team: str, player: str, minutes: float, pts: float) -> dict:
    """Shape written by ``player_model.project``: points live at ``stats['PTS']['mean']``."""
    return {
        "team": team,
        "player": player,
        "minutes": minutes,
        "stats": {"PTS": {"mean": pts, "variance": 1.0}},
    }


def _banner(alerts: tuple) -> str:
    return "\n".join(
        slate_render._injury_alert_banner(SimpleNamespace(injury_alerts=tuple(alerts)))
    )


def _prev_master() -> dict:
    return {
        "day": "2026-12-06",
        "board": [
            {
                "away": "LAC",
                "home": "MIN",
                "started": False,
                "total_mean": 223.1,
                "lines": {"tot_line": 217.5},
                "injuries_home": [],
                "injuries_away": [],
            }
        ],
        "player_projections": {
            "rows": [
                _live_projection("MIN", "LaMelo Ball", 34.0, 22.5),
                _live_projection("MIN", "Jaden McDaniels", 32.8, 17.1),
                _live_projection("MIN", "Deep Bench", 4.0, 1.0),
            ]
        },
    }


def test_detect_material_scratches_filters_bench_and_retriggers_on_late_scratch() -> None:
    prev = _prev_master()
    now = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    feed_1 = {
        "MIN": [
            InjuryNote(player="LaMelo Ball", status="Out", reported=now, note="Ankle", priority=1),
            InjuryNote(player="Deep Bench", status="Out", reported=now, note="Coach", priority=None),
        ]
    }
    t1 = injury_watch.detect_material_scratches(prev, feed_1)
    assert len(t1) == 1
    assert t1[0].player == "LaMelo Ball"

    # Same scratch already seen -> no trigger
    seen = {"MIN:lamelo ball": "Out"}
    assert injury_watch.detect_material_scratches(prev, feed_1, already_seen=seen) == []

    # Second late scratch (Jaden McDaniels DNP-ILLNESS) -> triggers again
    feed_2 = {
        "MIN": [
            InjuryNote(player="LaMelo Ball", status="Out", reported=now, note="Ankle", priority=1),
            InjuryNote(
                player="Jaden McDaniels",
                status="DNP-ILLNESS",
                reported=now,
                note="Illness",
                priority=2,
            ),
        ]
    }
    t2 = injury_watch.detect_material_scratches(prev, feed_2, already_seen=seen)
    assert len(t2) == 1
    assert t2[0].player == "Jaden McDaniels"


def test_evaluate_under_escalations_flags_high_priority_under() -> None:
    prev = _prev_master()
    new = {
        "board": [
            {
                "away": "LAC",
                "home": "MIN",
                "started": False,
                "total_mean": 212.0,
                "lines": {"tot_line": 217.5},
            }
        ]
    }
    triggers = [
        injury_watch.InjuryTrigger(
            team="MIN",
            player="Jaden McDaniels",
            prev_status="Active/Unlisted",
            new_status="DNP-ILLNESS",
            proj_min=32.8,
            proj_pts=17.1,
            priority=2,
            reason="32.8 proj min, 17.1 proj pts",
        )
    ]
    escs = injury_watch.evaluate_under_escalations(prev, new, triggers)
    assert len(escs) == 1
    assert escs[0].game == "LAC@MIN"
    assert "HIGH-PRIORITY UNDER 217.5" in escs[0].recommendation
    assert escs[0].market_edge_pts == 5.5


def test_missing_prior_total_is_unknown_and_skips_the_drop_branch() -> None:
    """A prior board row with no total is unknown, not the rebuilt total.

    Copying the new total made ``model_drop`` 0, so a high-usage scratch could
    not escalate on the drop, and a market-edge alert reported that zero drop.
    """
    trigger = injury_watch.InjuryTrigger(
        team="MIN",
        player="Anthony Edwards",
        prev_status="Active/Unlisted",
        new_status="Out",
        proj_min=34.0,
        proj_pts=24.0,
        priority=1,
        reason="34.0 proj min, 24.0 proj pts",
    )
    dropped = {
        "board": [
            {
                "away": "LAC",
                "home": "MIN",
                "started": False,
                "total_mean": 199.1,
                "lines": {"tot_line": 200.0},
            }
        ]
    }
    kept = injury_watch.evaluate_under_escalations(_prev_master(), dropped, [trigger])
    assert len(kept) == 1
    assert kept[0].old_total == 223.1
    assert kept[0].model_drop == -24.0
    assert "downgrade" in kept[0].recommendation

    missing = {"board": []}
    assert injury_watch.evaluate_under_escalations(missing, dropped, [trigger]) == []

    edged = {
        "board": [
            {
                "away": "LAC",
                "home": "MIN",
                "started": False,
                "total_mean": 199.1,
                "lines": {"tot_line": 223.1},
            }
        ]
    }
    escs = injury_watch.evaluate_under_escalations(missing, edged, [trigger])
    assert len(escs) == 1
    assert escs[0].old_total is None
    assert escs[0].model_drop is None
    assert escs[0].market_edge_pts == 24.0
    assert "+0.0" not in escs[0].recommendation


def test_run_injury_watch_triggers_refresh_and_toast(tmp_path: Path) -> None:
    prev_path = tmp_path / "nba_master_2026-12-06_0703ET.json"
    with open(prev_path, "w", encoding="utf-8") as f:
        json.dump(_prev_master(), f)

    toasts: list[tuple[str, str]] = []

    def _fake_refresh(alerts):
        md = tmp_path / "NBA_Master_Report_2026-12-06_1830ET.md"
        js = tmp_path / "nba_master_2026-12-06_1830ET.json"
        md.write_text("# refreshed\n", encoding="utf-8")
        new_data = {
            "board": [
                {
                    "away": "LAC",
                    "home": "MIN",
                    "started": False,
                    "total_mean": 212.0,
                    "lines": {"tot_line": 217.5},
                }
            ]
        }
        with open(js, "w", encoding="utf-8") as f:
            json.dump(new_data, f)
        return md, js

    now = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    res = injury_watch.run_injury_watch(
        "2026-12-06",
        reports_dir=tmp_path,
        fetch_injuries_fn=lambda: {
            "MIN": [
                InjuryNote(
                    player="LaMelo Ball", status="Out", reported=now, note="Ankle", priority=1
                )
            ]
        },
        refresh_slate_fn=_fake_refresh,
        toast_fn=lambda title, body: (toasts.append((title, body)) or True),
        enable_toast=True,
    )
    assert res.triggered is True
    assert res.toast_sent is True
    assert len(res.triggers) == 1
    assert len(res.escalations) == 1
    assert len(toasts) == 1
    assert "HIGH-PRIORITY UNDER: LAC@MIN" in toasts[0][0]
    assert "LaMelo Ball" in toasts[0][1]

    # Second poll with same scratch should not re-trigger
    res2 = injury_watch.run_injury_watch(
        "2026-12-06",
        reports_dir=tmp_path,
        fetch_injuries_fn=lambda: {
            "MIN": [
                InjuryNote(
                    player="LaMelo Ball", status="Out", reported=now, note="Ankle", priority=1
                )
            ]
        },
        refresh_slate_fn=_fake_refresh,
        toast_fn=lambda title, body: (toasts.append((title, body)) or True),
        enable_toast=True,
    )
    assert res2.triggered is False
    assert len(toasts) == 1


def test_render_markdown_includes_injury_alert_banner() -> None:
    now = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    proj = GameProjection(
        event_id="g1",
        away="LAC",
        home="MIN",
        tip=now,
        status="STATUS_SCHEDULED",
        started=False,
        home_pts=107.0,
        away_pts=105.0,
        margin_mean=2.0,
        margin_sd=14.7,
        total_mean=212.0,
        total_sd=18.6,
        total_p10=188.0,
        total_p90=236.0,
        p_home=0.55,
        p_ot=0.04,
        poss=99.0,
        lines=None,
    )
    res = SlateResult(
        day="2026-12-06",
        run_utc=now,
        config=SlateConfig(),
        state_summary={
            "games_in_store": 100,
            "season_games_fitted": 20,
            "season": "2026-27",
            "last_result_day": "2026-12-05",
            "params_source": "tuned:nba_team_model.json",
            "noise": {"sigma_margin": 14.7, "sigma_total": 18.6, "sigma_e": 10.9, "rho": 0.12},
        },
        projections=(proj,),
        candidates=(),
        portfolio=Portfolio(0, 0.0, 0.0, 0.0, None, None, None, None, None),
        ratings={"MIN": {"off_per100": 1.0, "def_per100": 5.2, "net_per100": 6.2, "elo": 1615}},
        injury_alerts=(
            {
                "team": "MIN",
                "player": "Jaden McDaniels",
                "prev_status": "Active/Unlisted",
                "new_status": "DNP-ILLNESS",
                "reason": "32.8 proj min, 17.1 proj pts",
                "recommendation": "HIGH-PRIORITY UNDER 217.5",
            },
        ),
    )
    text = slate_render.render_markdown(res)
    assert "## HIGH-PRIORITY INJURY & UNDER ESCALATION" in text
    assert "Jaden McDaniels" in text
    assert "HIGH-PRIORITY UNDER 217.5" in text


def test_live_points_and_name_key_match_material_scratches() -> None:
    """Jokić/Jokic and P.J./PJ match. Points are read from stats['PTS']['mean']."""
    prev = {
        "board": [
            {
                "away": "LAC",
                "home": "DEN",
                "started": False,
                "injuries_home": [],
                "injuries_away": [],
            },
            {
                "away": "DAL",
                "home": "LAL",
                "started": False,
                "injuries_home": [],
                "injuries_away": [],
            },
        ],
        "player_projections": {
            "rows": [
                _live_projection("DEN", "Nikola Jokić", 34.2, 26.4),
                _live_projection("DAL", "P.J. Washington", 28.0, 14.0),
                _live_projection("DEN", "Jamal Murray", 15.0, 18.0),
            ]
        },
    }
    now = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    feed = {
        "DEN": [
            InjuryNote(player="Nikola Jokic", status="Out", reported=now, note="", priority=None),
            InjuryNote(player="Jamal Murray", status="Out", reported=now, note="", priority=None),
        ],
        "DAL": [
            InjuryNote(player="PJ Washington", status="Out", reported=now, note="", priority=None),
        ],
    }
    triggers = {t.player: t for t in injury_watch.detect_material_scratches(prev, feed)}
    assert set(triggers) == {"Nikola Jokic", "PJ Washington", "Jamal Murray"}
    assert triggers["Nikola Jokic"].proj_min == 34.2
    assert triggers["Nikola Jokic"].proj_pts == 26.4
    assert triggers["PJ Washington"].proj_min == 28.0
    assert triggers["Jamal Murray"].proj_pts == 18.0
    already = {
        "board": [
            {
                "away": "LAC",
                "home": "DEN",
                "started": False,
                "injuries_home": [{"player": "Nikola Jokić", "status": "Out"}],
                "injuries_away": [],
            },
            {
                "away": "DAL",
                "home": "LAL",
                "started": False,
                "injuries_home": [],
                "injuries_away": [],
            },
        ],
        "player_projections": prev["player_projections"],
    }
    again = {t.player for t in injury_watch.detect_material_scratches(already, feed)}
    assert "Nikola Jokic" not in again
    assert again == {"PJ Washington", "Jamal Murray"}


def test_report_is_written_after_escalation_and_includes_recommendation(tmp_path: Path) -> None:
    prev_path = tmp_path / "nba_master_2026-12-06_0703ET.json"
    prev_path.write_text(json.dumps(_prev_master()), encoding="utf-8")
    md = tmp_path / "NBA_Master_Report_2026-12-06_1830ET.md"
    js = tmp_path / "nba_master_2026-12-06_1830ET.json"
    calls: list[tuple] = []

    def _fake_refresh(alerts):
        calls.append(tuple(alerts))
        md.write_text(_banner(alerts), encoding="utf-8")
        new_data = {
            "board": [
                {
                    "away": "LAC",
                    "home": "MIN",
                    "started": False,
                    "total_mean": 212.0,
                    "lines": {"tot_line": 217.5},
                }
            ]
        }
        js.write_text(json.dumps(new_data), encoding="utf-8")
        return md, js

    now = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    res = injury_watch.run_injury_watch(
        "2026-12-06",
        reports_dir=tmp_path,
        fetch_injuries_fn=lambda: {
            "MIN": [
                InjuryNote(
                    player="LaMelo Ball", status="Out", reported=now, note="Ankle", priority=1
                )
            ]
        },
        refresh_slate_fn=_fake_refresh,
        toast_fn=lambda _title, _body: True,
        enable_toast=False,
    )
    text = Path(res.refreshed_report).read_text(encoding="utf-8")
    assert "HIGH-PRIORITY UNDER 217.5 (model 212.0, edge +5.5 pts)" in text
    assert "## HIGH-PRIORITY INJURY & UNDER ESCALATION" in text
    assert any(a.get("recommendation") for a in calls[-1])


def test_escalation_heading_absent_when_scratch_has_no_recommendation(tmp_path: Path) -> None:
    prev = _prev_master()
    prev["board"][0]["total_mean"] = 220.0
    prev["board"][0]["lines"] = {"tot_line": 220.5}
    prev["player_projections"] = {
        "rows": [_live_projection("MIN", "Bench Guy", 4.0, 1.0)]
    }
    prev_path = tmp_path / "nba_master_2026-12-06_0703ET.json"
    prev_path.write_text(json.dumps(prev), encoding="utf-8")
    md = tmp_path / "NBA_Master_Report_2026-12-06_1830ET.md"
    js = tmp_path / "nba_master_2026-12-06_1830ET.json"

    def _fake_refresh(alerts):
        md.write_text(_banner(alerts), encoding="utf-8")
        new_data = {
            "board": [
                {
                    "away": "LAC",
                    "home": "MIN",
                    "started": False,
                    "total_mean": 220.0,
                    "lines": {"tot_line": 220.5},
                }
            ]
        }
        js.write_text(json.dumps(new_data), encoding="utf-8")
        return md, js

    now = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    res = injury_watch.run_injury_watch(
        "2026-12-06",
        reports_dir=tmp_path,
        fetch_injuries_fn=lambda: {
            "MIN": [
                InjuryNote(
                    player="Bench Guy", status="Out", reported=now, note="Coach", priority=1
                )
            ]
        },
        refresh_slate_fn=_fake_refresh,
        enable_toast=False,
    )
    text = Path(res.refreshed_report).read_text(encoding="utf-8")
    assert "## HIGH-PRIORITY INJURY & UNDER ESCALATION" not in text
    assert res.escalations == ()
    assert res.triggered is True


def test_injury_banner_omits_heading_without_recommendation() -> None:
    text = "\n".join(
        slate_render._injury_alert_banner(
            SimpleNamespace(
                injury_alerts=(
                    {
                        "team": "MIN",
                        "player": "Jaden McDaniels",
                        "prev_status": "Active/Unlisted",
                        "new_status": "Out",
                        "reason": "priority 1",
                    },
                )
            )
        )
    )
    assert text == ""
    assert "HIGH-PRIORITY INJURY & UNDER ESCALATION" not in text


def _refuse_refresh(_alerts: tuple) -> tuple[Path, Path]:
    raise AssertionError("no refresh")


def test_dead_lock_does_not_block_the_rest_of_the_day(tmp_path: Path) -> None:
    prev_path = tmp_path / "nba_master_2026-12-06_0703ET.json"
    prev_path.write_text(json.dumps(_prev_master()), encoding="utf-8")
    lock = tmp_path / "injury_watch_2026-12-06.lock"
    lock.write_text("4194304", encoding="utf-8")
    calls: list[int] = []
    res = injury_watch.run_injury_watch(
        "2026-12-06",
        reports_dir=tmp_path,
        fetch_injuries_fn=lambda: calls.append(1) or {},
        refresh_slate_fn=_refuse_refresh,
        enable_toast=False,
    )
    assert calls == [1]
    assert res.note == "No material new scratches detected"
    assert not lock.exists()


def test_live_lock_still_blocks(tmp_path: Path) -> None:
    prev_path = tmp_path / "nba_master_2026-12-06_0703ET.json"
    prev_path.write_text(json.dumps(_prev_master()), encoding="utf-8")
    lock = tmp_path / "injury_watch_2026-12-06.lock"
    lock.write_text(str(os.getpid()), encoding="utf-8")
    calls: list[int] = []
    res = injury_watch.run_injury_watch(
        "2026-12-06",
        reports_dir=tmp_path,
        fetch_injuries_fn=lambda: calls.append(1) or {},
        refresh_slate_fn=_refuse_refresh,
        enable_toast=False,
    )
    assert calls == []
    assert res.note == "Injury watch refresh already in progress"
    assert lock.is_file()


def test_watch_command_rewrites_report_without_a_second_slate(tmp_path: Path, monkeypatch) -> None:
    """The second refresh call stamps the recommendation onto the slate already run."""
    from dataclasses import dataclass

    from outlier_nba import cli

    slate_calls: list[tuple] = []
    writes: list[tuple] = []

    @dataclass
    class _Result:
        injury_alerts: tuple = ()

    def fake_slate(slate_args):
        slate_calls.append(tuple(slate_args.injury_alerts))
        report = tmp_path / "NBA_Master_Report_2026-12-06_1800ET.md"
        data = tmp_path / "nba_master_2026-12-06_1800ET.json"
        report.write_text("slate\n", encoding="utf-8")
        data.write_text("{}", encoding="utf-8")
        slate_args._last_outputs["report"] = report
        slate_args._last_outputs["data"] = data
        slate_args._last_outputs["result"] = _Result()
        return 0

    def fake_write(result, out_dir):
        writes.append(tuple(result.injury_alerts))
        report = out_dir / "NBA_Master_Report_2026-12-06_1800ET.md"
        data = out_dir / "nba_master_2026-12-06_1800ET.json"
        report.write_text(result.injury_alerts[0]["recommendation"], encoding="utf-8")
        data.write_text("{}", encoding="utf-8")
        return report, data

    def fake_watch(*_args, **kwargs):
        refresh = kwargs["refresh_slate_fn"]
        refresh(())
        refresh(({"recommendation": "HIGH-PRIORITY UNDER 217.5"},))
        return injury_watch.WatchResult(
            day="2026-12-06", triggered=False, triggers=(), escalations=()
        )

    monkeypatch.setattr(cli, "run_slate_cmd", fake_slate)
    monkeypatch.setattr("outlier_nba.slate_report.write_outputs", fake_write)
    monkeypatch.setattr(injury_watch, "run_injury_watch", fake_watch)
    code = cli.run_watch_injuries_cmd(
        SimpleNamespace(
            date="2026-12-06",
            draws=200,
            store=None,
            cache_dir=None,
            out_dir=tmp_path,
            no_toast=True,
        )
    )
    assert code == 0
    assert slate_calls == [()]
    assert writes == [({"recommendation": "HIGH-PRIORITY UNDER 217.5"},)]


def test_player_projection_map_reads_points_from_the_producer_shape() -> None:
    """``player_model.project`` nests points under ``stats["PTS"]["mean"]``.

    Reading only the flat ``pts_mean`` spelling left every ``proj_pts`` at 0.0, so a
    high-scoring scratch below the 20-minute floor produced no trigger at all.
    """
    master = {
        "board": [
            {
                "away": "DEN",
                "home": "MIN",
                "started": False,
                "total_mean": 230.0,
                "injuries_home": [],
                "injuries_away": [],
            }
        ],
        "player_projections": {
            "rows": [
                {
                    "event_id": "1",
                    "team": "MIN",
                    "player": "Anthony Edwards",
                    "minutes": 18.0,
                    "stats": {"PTS": {"mean": 24.3, "variance": 30.0}},
                }
            ]
        },
    }
    assert injury_watch.player_projection_map(master) == {
        ("MIN", "anthony edwards"): {"min": 18.0, "pts": 24.3}
    }

    now = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    feed = {
        "MIN": [
            InjuryNote(player="Anthony Edwards", status="Out", reported=now, note="", priority=None)
        ]
    }
    triggers = injury_watch.detect_material_scratches(master, feed)
    assert [t.player for t in triggers] == ["Anthony Edwards"]
    assert triggers[0].proj_pts == 24.3
    assert "24.3 proj pts" in triggers[0].reason
