"""19:45 NFL lookahead: next scheduled slate, and it must not own *_latest."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EARLY_SCRIPT = REPO_ROOT / "scripts" / "run_nfl_early_pipeline.ps1"
MORNING_SCRIPT = REPO_ROOT / "scripts" / "run_nfl_full_pipeline.ps1"
PACK_REFRESH_SCRIPT = REPO_ROOT / "scripts" / "refresh_nfl_pack.ps1"
FIXTURES_DIR = Path(__file__).parent / "fixtures" / "nfl"


def test_next_game_date_keeps_saturday_and_christmas_friday():
    """Friday 2026-12-18 must land on Saturday 12-19, not Sunday 12-20.

    Thursday 2026-12-24 must land on Christmas Friday, not the following Sunday.
    A Wednesday game is included so the fix cannot be a longer weekday list.
    """
    from outlier_nfl.weekly import next_game_date

    saturday = "2026-12-19T21:00:00Z"  # 4:00 PM ET Saturday
    sunday = "2026-12-20T18:00:00Z"
    christmas = "2026-12-25T18:00:00Z"  # 1:00 PM ET Friday
    week_after = "2026-12-27T18:00:00Z"
    wednesday = "2026-12-23T18:00:00Z"
    got = {
        "saturday": next_game_date(
            [{"scheduledTime": saturday}, {"startTime": sunday}],
            date(2026, 12, 18),
        ),
        "christmas": next_game_date(
            [{"scheduledTime": christmas}, {"scheduledTime": week_after}],
            date(2026, 12, 24),
        ),
        "wednesday": next_game_date(
            [{"scheduledTime": wednesday}, {"scheduledTime": week_after}],
            date(2026, 12, 22),
        ),
    }
    assert got == {
        "saturday": "2026-12-19",
        "christmas": "2026-12-25",
        "wednesday": "2026-12-23",
    }


def test_next_game_date_is_blank_when_nothing_is_later():
    from outlier_nfl.weekly import next_game_date

    today = date(2026, 12, 18)
    assert next_game_date([], today) is None
    assert next_game_date([{"scheduledTime": "2026-12-18T21:00:00Z"}], today) is None


def test_next_game_date_uses_eastern_slate_across_utc_midnight():
    """8:20 PM ET Sunday is 01:20Z Monday; the slate date stays Sunday."""
    from outlier_nfl.weekly import next_game_date

    assert next_game_date(
        [{"scheduledTime": "2026-12-21T01:20:00Z"}],
        date(2026, 12, 19),
    ) == "2026-12-20"


def test_next_game_date_crosses_the_betting_week():
    """Monday night's lookahead still sees next Thursday, past this week's Monday."""
    from outlier_nfl.weekly import next_game_date

    assert next_game_date(
        [{"scheduledTime": "2026-12-24T01:15:00Z"}],  # Wed 8:15 PM ET is still Wednesday
        date(2026, 12, 21),
    ) == "2026-12-23"
    assert next_game_date(
        [{"scheduledTime": "2026-12-25T01:15:00Z"}],  # Thu 8:15 PM ET
        date(2026, 12, 21),
    ) == "2026-12-24"


def test_early_script_uses_the_schedule_and_does_not_publish_latest():
    script = EARLY_SCRIPT.read_text(encoding="utf-8")
    assert "DayOfWeek" not in script
    assert "next_game_date" in script
    # Windows PowerShell 5.1 strips embedded double quotes from python -c.
    code = script.split("$code = @'\n", 1)[1].split("\n'@", 1)[0]
    assert '"' not in code
    compile(code, str(EARLY_SCRIPT), "exec")
    assert "--no-write-latest" in script
    # Morning 08:00 and the pack refresh keep publishing the current card.
    morning = MORNING_SCRIPT.read_text(encoding="utf-8")
    assert "--no-write-latest" not in morning
    assert "outlier_nfl.pipeline --date $Date" in morning
    refresh = PACK_REFRESH_SCRIPT.read_text(encoding="utf-8")
    assert "--no-write-latest" not in refresh


def test_lookahead_cli_does_not_write_latest(monkeypatch):
    from outlier_nfl.pipeline import main

    captured: dict = {}

    class _Pipeline:
        def __init__(self, data_dir):
            del data_dir

        def run(self, **kwargs):
            captured.update(kwargs)
            return {"status": "OK", "date": kwargs.get("date"), "best_bets_counts": {}}

    monkeypatch.setattr("outlier_nfl.pipeline.NflPipeline", _Pipeline)
    monkeypatch.setattr(
        sys, "argv",
        ["outlier_nfl.pipeline", "--date", "2026-12-19", "--no-write-latest"],
    )
    assert main() == 0
    assert captured["write_latest"] is False


def test_morning_cli_still_leaves_write_latest_to_the_run_default(monkeypatch):
    from outlier_nfl.pipeline import main

    captured: dict = {}

    class _Pipeline:
        def __init__(self, data_dir):
            del data_dir

        def run(self, **kwargs):
            captured.update(kwargs)
            return {"status": "OK", "date": kwargs.get("date"), "best_bets_counts": {}}

    monkeypatch.setattr("outlier_nfl.pipeline.NflPipeline", _Pipeline)
    monkeypatch.setattr(sys, "argv", ["outlier_nfl.pipeline", "--date", "2026-12-14"])
    assert main() == 0
    assert captured.get("write_latest") is None


def test_write_latest_false_does_not_replace_aliases(tmp_path):
    from outlier_nfl.pipeline import NflPipeline

    normalized = tmp_path / "NFL" / "normalized"
    normalized.mkdir(parents=True)
    sentinel = '{"sentinel": "morning-card"}'
    latest_names = (
        "nfl_props_latest.json",
        "nfl_games_latest.json",
        "nfl_best_bets_latest.json",
        "nfl_run_pointer_latest.json",
    )
    for name in latest_names:
        (normalized / name).write_text(sentinel, encoding="utf-8")

    summary = NflPipeline(data_dir=tmp_path).run(
        date="2026-09-13",
        offline_fixtures_dir=FIXTURES_DIR,
        write_latest=False,
        reports_dir=tmp_path / "reports" / "NFL",
    )

    assert summary["status"] == "OK"
    assert (normalized / "nfl_props_2026-09-13.json").exists()
    for name in latest_names:
        assert (normalized / name).read_text(encoding="utf-8") == sentinel
