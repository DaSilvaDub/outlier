"""Offline coverage for cached player boxes and their one-time historical upgrade."""

from pathlib import Path

import pytest

from outlier_nba.ingest import espn
from outlier_nba.ingest.player_logs import backfill_player_logs, load_player_logs


def _board(status="STATUS_FINAL"):
    return {
        "events": [
            {
                "id": "123",
                "date": "2026-12-05T02:00Z",
                "season": {"type": 2, "year": 2027},
                "competitions": [
                    {
                        "status": {"type": {"name": status}},
                        "competitors": [
                            {"homeAway": "home", "team": {"abbreviation": "SA"}, "score": "100"},
                            {"homeAway": "away", "team": {"abbreviation": "BOS"}, "score": "95"},
                        ],
                    }
                ],
            }
        ]
    }


def _summary():
    return {
        "header": {"id": "123"},
        "boxscore": {
            "players": [
                {
                    "team": {"abbreviation": "SA"},
                    "statistics": [
                        {
                            "labels": ["MIN", "AST", "PTS", "3PT", "REB"],
                            "athletes": [
                                {
                                    "athlete": {"id": str(i), "displayName": f"Player {i}"},
                                    "stats": [minute, "4", "20", three, "5"],
                                    "didNotPlay": i == 1,
                                }
                                for i, (minute, three) in enumerate(
                                    [
                                        ("32:30", "3-9"),
                                        ("30", "0-0"),
                                        ("0", "0-0"),
                                        ("10", "--"),
                                        ("NaN", "0-0"),
                                        ("10", "2-1"),
                                    ]
                                )
                            ],
                        }
                    ],
                }
            ],
        },
    }


def test_final_prior_days_only_and_minutes(tmp_path: Path) -> None:
    cache = espn.EspnCache(tmp_path)
    cache.put_scoreboard("20261204", _board())
    cache.put_summary("123", _summary())
    assert not load_player_logs(tmp_path, "2026-12-04")
    (row,) = load_player_logs(tmp_path, "2026-12-05")
    assert (row.team, row.game_date, row.minutes) == ("SAS", "2026-12-04", 32.5)
    assert (row.pts, row.reb, row.ast, row.fg3m) == (20, 5, 4, 3)
    assert row.possessions is None
    cache.put_scoreboard("20261204", _board("STATUS_IN_PROGRESS"))
    assert not load_player_logs(tmp_path, "2026-12-05")


def test_historical_upgrade_preserves_team_box_and_resumes(tmp_path: Path) -> None:
    cache = espn.EspnCache(tmp_path)
    cache.put_scoreboard("20261204", _board())
    teams = [
        {
            "homeAway": side,
            "statistics": [
                {"name": "fieldGoalsMade-fieldGoalsAttempted", "displayValue": "40-90"},
                {"name": "freeThrowsMade-freeThrowsAttempted", "displayValue": "10-20"},
                {"name": "offensiveRebounds", "displayValue": "8"},
                {"name": "totalTurnovers", "displayValue": "12"},
            ],
        }
        for side in ("home", "away")
    ]
    cache.put_summary("123", {"boxscore": {"teams": teams}})
    assert not load_player_logs(tmp_path, "2026-12-05")
    throttle = espn.Throttle(sleep=lambda _: None)
    report = backfill_player_logs(
        tmp_path, "2026-12-05", fetch=lambda _: _summary(), throttle=throttle
    )
    assert report == {"games": 1, "requested": 1, "updated": 1, "missing": 0}
    assert load_player_logs(tmp_path, "2026-12-05")[0].possessions == pytest.approx(102.8)
    assert backfill_player_logs(tmp_path, "2026-12-05", fetch=pytest.fail)["requested"] == 0


def test_mismatched_id_and_conflicting_rows(tmp_path: Path) -> None:
    cache = espn.EspnCache(tmp_path)
    cache.put_scoreboard("20261204", _board())
    payload = _summary()
    payload["header"]["id"] = "456"
    cache.put_summary("123", payload)
    assert not load_player_logs(tmp_path, "2026-12-05")
    payload["header"]["id"] = "123"
    rows = payload["boxscore"]["players"][0]["statistics"][0]["athletes"]
    rows.append({**rows[0], "stats": ["20", "2", "15", "0-2", "0"]})
    cache.put_summary("123", payload)
    assert not load_player_logs(tmp_path, "2026-12-05")
