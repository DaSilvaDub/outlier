"""The scheduled NBA audit treats an empty slate as nothing to audit, never as a missing delivery."""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import sys
import types
from pathlib import Path
from urllib.error import URLError

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "generate_scheduled_nba_audit.py"


@pytest.fixture
def audit_module(monkeypatch):
    # The script imports three modules from the nba-master-betting-pipeline skill at import
    # time. Stub them so the test runs anywhere; verify_delivery is what the tests observe.
    calls = []

    def verify_delivery(day, roots):
        calls.append(day)
        raise ValueError(f"No complete matching pre-tip delivery for {day}")

    stubs = {
        "pregame_report_export": types.SimpleNamespace(TEAM_CODES={}),
        "verify_pregame_delivery": types.SimpleNamespace(verify_delivery=verify_delivery),
        "export_deliverables": types.SimpleNamespace(DESKTOP_TODAY=Path("d"), DRIVE_TODAY=Path("g")),
    }
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("generate_scheduled_nba_audit_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.verify_calls = calls
    return module


def test_empty_scoreboard_is_an_off_day_and_skips_the_delivery_check(audit_module):
    seen = []

    def feed(path):
        seen.append(path)
        return {"events": []}

    assert audit_module.audit("2026-12-09", (Path("d"), Path("g")), feed=feed) is None
    assert seen == ["scoreboard?dates=20261209&limit=100"]
    assert audit_module.verify_calls == []


def test_a_game_day_without_a_delivery_still_fails(audit_module):
    feed = lambda path: {"events": [{"id": "1"}]}
    with pytest.raises(ValueError, match="No complete matching pre-tip delivery"):
        audit_module.audit("2026-12-10", (Path("d"), Path("g")), feed=feed)
    assert audit_module.verify_calls == ["2026-12-10"]


def test_a_scoreboard_outage_is_not_mistaken_for_an_off_day(audit_module):
    def feed(path):
        raise URLError("getaddrinfo failed")

    with pytest.raises(URLError):
        audit_module.audit("2026-12-09", (Path("d"), Path("g")), feed=feed)
    # A payload with no "events" key is malformed, not empty.
    with pytest.raises(KeyError):
        audit_module.audit("2026-12-09", (Path("d"), Path("g")), feed=lambda path: {})
    assert audit_module.verify_calls == []


def test_a_pickem_fair_home_spread_is_scored(audit_module, tmp_path):
    """0.0 is a real pick'em. A truthy check drops it and leaves the winner unscored."""
    day = "2026-12-13"
    source = tmp_path / "snap"
    source.mkdir()
    master = b"<!-- scheduled-nba-research-baseline -->\n**NO BET / 0.00u.**\n"
    matchup = (
        b"<!-- scheduled-nba-research-baseline -->\n"
        b"**NO BET.**\n"
        b"- Projected total: 220.0\n"
        b"- Fair home spread: 0.0\n"
        b"- Projected possessions: 98.5\n"
    )
    names = {
        f"{day}_master_daily_report.md": master,
        f"{day}_LAL_at_BOS_master.md": matchup,
    }
    for name, data in names.items():
        (source / name).write_bytes(data)
    receipt = {
        "snapshot_paths": [str(source)],
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in names.items()},
    }
    audit_module.verify_delivery = lambda _day, _roots: receipt

    def feed(path):
        teams = [
            {"homeAway": "away", "team": {"abbreviation": "LAL", "id": "13"}, "score": "100"},
            {"homeAway": "home", "team": {"abbreviation": "BOS", "id": "2"}, "score": "110"},
        ]
        if path.startswith("scoreboard"):
            return {
                "events": [
                    {
                        "id": "401",
                        "competitions": [
                            {"competitors": teams, "status": {"type": {"completed": True}}}
                        ],
                    }
                ]
            }
        return {
            "header": {
                "competitions": [
                    {
                        "id": "401",
                        "competitors": teams,
                        "status": {"type": {"completed": True}},
                    }
                ]
            }
        }

    out = tmp_path / "out"
    assert audit_module.audit(day, (out,), feed=feed) == 1
    csvs = list(out.rglob("projection_errors.csv"))
    assert len(csvs) == 1
    rows = list(csv.DictReader(csvs[0].open(encoding="utf-8")))
    assert rows[0]["fair_home_spread"] == "0.0"
    # 0.0 does not pick home, and home won, so the direction call is wrong — but it is scored.
    assert rows[0]["winner_correct"] == "False"
