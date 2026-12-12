"""The scheduled NBA audit treats an empty slate as nothing to audit, never as a missing delivery."""

from __future__ import annotations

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
