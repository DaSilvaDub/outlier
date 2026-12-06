"""The weekly runner must let each slate run refresh its own tape.

``weekly.main`` used to call ``pipeline._refresh_tape(..., None)`` with no run mode.
That fails closed: the tape was written under ``tape/replay/<slate>/<as_of>/`` (a
path the following live run never reads, so the run logged ``Matchup tape REFUSED``)
and the injury report was rejected as not point-in-time, so every row lost its
injury pillar and nothing could validate. Each slate run knows its own mode
(live / replay / retrospective), so the refresh belongs inside ``NflPipeline.run``.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import outlier_nfl.weekly as weekly


class _StubPipeline:
    """Records the keyword arguments of every per-slate ``run`` call."""

    def __init__(self, tmp_path: Path) -> None:
        self.calls: list[dict[str, Any]] = []
        self.normalized_dir = tmp_path / "normalized"
        self.normalized_dir.mkdir(parents=True, exist_ok=True)

    def run(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        raise _Stop


class _Stop(Exception):
    """Abort run_week after the first slate; only the call arguments matter."""


def _events() -> list[dict[str, Any]]:
    return [{"scheduledTime": "2026-12-06T18:00:00Z"}, {"scheduledTime": "2026-12-07T01:15:00Z"}]


def test_run_week_forwards_refresh_tape_to_each_slate_run(tmp_path):
    pipeline = _StubPipeline(tmp_path)
    try:
        weekly.run_week(
            pipeline,  # type: ignore[arg-type]
            date(2026, 12, 2),
            events=_events(),
            reports_dir=tmp_path / "reports",
            refresh_tape=True,
        )
    except _Stop:
        pass
    assert pipeline.calls and pipeline.calls[0]["refresh_tape"] is True


def test_run_week_does_not_refresh_tape_by_default(tmp_path):
    pipeline = _StubPipeline(tmp_path)
    try:
        weekly.run_week(
            pipeline,  # type: ignore[arg-type]
            date(2026, 12, 2),
            events=_events(),
            reports_dir=tmp_path / "reports",
        )
    except _Stop:
        pass
    assert pipeline.calls[0].get("refresh_tape", False) is False


def _run_main(monkeypatch, tmp_path, argv: list[str]) -> dict[str, Any]:
    seen: dict[str, Any] = {"pre_refresh": 0}

    def fake_run_week(_pipeline, _today, **kwargs):
        seen["kwargs"] = kwargs
        return {"dates": [], "per_date": {}, "counts": {}, "report": "x"}

    def fake_refresh(*_a, **_k):
        seen["pre_refresh"] += 1
        return tmp_path

    monkeypatch.setattr(weekly, "run_week", fake_run_week)
    monkeypatch.setattr(weekly, "NflPipeline", lambda **_k: object(), raising=True)
    # Guard: the old code path imported and called this private helper.
    monkeypatch.setattr(weekly, "_refresh_tape", fake_refresh, raising=False)
    weekly.main(["--today", "2026-12-02", "--data-dir", str(tmp_path), *argv])
    return seen


def test_main_refreshes_tape_per_slate_not_up_front(monkeypatch, tmp_path):
    seen = _run_main(monkeypatch, tmp_path, [])
    assert seen["pre_refresh"] == 0, "weekly must not pre-refresh with an unknown run mode"
    assert seen["kwargs"]["refresh_tape"] is True


def test_main_no_refresh_tape_flag_disables_refresh(monkeypatch, tmp_path):
    seen = _run_main(monkeypatch, tmp_path, ["--no-refresh-tape"])
    assert seen["pre_refresh"] == 0
    assert seen["kwargs"]["refresh_tape"] is False
