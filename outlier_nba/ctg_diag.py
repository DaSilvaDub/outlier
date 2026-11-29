"""Diagnostic-only CTG columns for ``team_ratings.csv`` (Task 13). They change no probability.

CTG season tables are garbage-time filtered, NOT opponent-adjusted and use CTG's own possession
definition, so the values are labelled ``raw`` and are never mixed into a model column. They are
read through ``ctg.snapshot_asof`` (strictly before the slate's Eastern midnight), so a capture
taken on or after the slate day is invisible. With no store, no capture, or a store this code
cannot read, every column is blank: a diagnostic must never break a run.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from pathlib import Path

from outlier_nba.ingest import ctg

CTG_DIAG_FIELDS = ("ctg_net_raw", "ctg_l2w_net_raw", "ctg_asof", "ctg_gp")
_BLANK: dict[str, object] = {f: "" for f in CTG_DIAG_FIELDS}


def blank_diag() -> dict[str, object]:
    return dict(_BLANK)


def _diff(off: float | None, deff: float | None) -> float | str:
    return "" if off is None or deff is None else round(off - deff, 3)


def _games(w: float | None, lo: float | None) -> int | str:
    return "" if w is None or lo is None else int(round(w + lo))


def _row(metrics: Mapping[str, float | None], asof: str, *, summary: bool) -> dict[str, object]:
    return {
        "ctg_net_raw": _diff(metrics.get("off_pts_poss"), metrics.get("def_pts_poss")),
        "ctg_l2w_net_raw": _diff(metrics.get("l2w_off_pts_poss"), metrics.get("l2w_def_pts_poss"))
        if summary
        else "",
        "ctg_asof": asof,
        "ctg_gp": _games(metrics.get("w"), metrics.get("l")),
    }


def ctg_diag_rows(store: Path | None, season: str, slate_date: str) -> dict[str, dict[str, object]]:
    """``team -> diagnostic columns`` from the latest capture before the slate; ``{}`` if none.

    Prefers the SUMMARY table (it also carries the last-two-weeks columns) and falls back to
    FOURFACTORS for the season-to-date net rating and games played.
    """
    path = store if store is not None else ctg.default_store()
    if not path.exists():
        return {}
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return {}
    try:
        for table in ("summary", "fourfactors"):
            snap = ctg.snapshot_asof(conn, table, season, slate_date)
            if snap is not None:
                asof = snap.as_of_utc.isoformat(timespec="seconds")
                return {
                    team: _row(metrics, asof, summary=table == "summary")
                    for team, metrics in snap.teams.items()
                }
    except sqlite3.Error:  # a v1 store or a store another process is migrating
        return {}
    finally:
        conn.close()
    return {}
