"""Post-settle minutes tags: did a settled NBA prop meet a CTG minutes or blowout flag?

A **diagnostic**, never a feature. It joins settled NBA player-prop decisions in the feedback
ledger (opened read-only) to the CTG Game Summary store (``ingest/ctg_summary``) by Eastern game
date and player name, and tags the ones whose player carried a minutes-shock signal:

* ``low_minutes``  - CTG: "much lower minutes than average" (injury, foul trouble, blowout bench)
* ``high_minutes`` - CTG: "much higher minutes than average"
* ``foul_trouble`` - 5 or more fouls
* ``garbage_time`` - CTG filtered garbage-time minutes out of that game (a blowout)

Read it carefully:

* The email lists a player only when his box score was far from typical, so the flags are
  **selected on the outcome**. "Untagged" means *not listed*, never *normal minutes*. Tag rates
  among losses versus wins are a clue about why bets missed, not an unbiased rate.
* The tags exist only after the game. They must never feed a pre-game price or a pack.
* A name that maps to two teams on one date is skipped, not guessed.
* This module never writes: the ledger is opened ``mode=ro`` and output is stdout or a file the
  caller names outside ``calibration/`` and ``data/``.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from outlier_nba.identity import name_key
from outlier_nba.ratings.possessions import ET

TAGS = ("low_minutes", "high_minutes", "foul_trouble", "garbage_time")
CAVEAT = (
    "CTG lists only players whose box score was far from typical: untagged means not listed, "
    "not normal. Post-game diagnostic only; never a pre-game feature."
)
_SELECTION = re.compile(r"^(?P<player>.+?) - (?P<market>\S+) (?P<side>OVER|UNDER) (?P<line>\S+)$")
_FOUL_OUT = 5


@dataclass(frozen=True)
class SettledProp:
    decision_id: str
    day: date  # Eastern date of tip-off
    player: str
    key: str
    market: str
    side: str
    line: str
    result: str  # "win" | "loss" | "push"
    units: float | None
    pnl: float | None


@dataclass(frozen=True)
class Tagged:
    prop: SettledProp
    tags: tuple[str, ...]
    team: str | None
    minutes: int | None
    ambiguous: bool = False


@dataclass
class Summary:
    """Counts by (side, tag-or-'untagged'): n, win, loss, push and summed pnl."""

    cells: dict[tuple[str, str], Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    pnl: dict[tuple[str, str], float] = field(default_factory=lambda: defaultdict(float))

    def add(self, side: str, tag: str, result: str, pnl: float | None) -> None:
        cell = self.cells[(side, tag)]
        cell["n"] += 1
        cell[result] += 1
        self.pnl[(side, tag)] += pnl or 0.0


def parse_selection(selection: str) -> tuple[str, str, str, str] | None:
    """``(player, market, side, line)`` from ``"Name - PTS OVER 24.5"``; None if not a prop."""
    m = _SELECTION.match(selection.strip())
    return (m["player"], m["market"], m["side"], m["line"]) if m else None


def _result(raw: str) -> str | None:
    text = (raw or "").strip().lower()
    for word, out in (("w", "win"), ("l", "loss"), ("p", "push")):
        if text.startswith(word):
            return out
    return None


def read_settled_props(ledger: Path, since: date | None = None) -> list[SettledProp]:
    """Settled NBA player-prop decisions. The ledger is opened read-only and never migrated."""
    uri = f"file:{Path(ledger).as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        rows = conn.execute(
            "SELECT d.decision_id, s.event_starts_at, s.selection, x.win_loss_push, d.units, x.pnl"
            " FROM settlements AS x"
            " JOIN decisions AS d ON d.decision_id = x.decision_id"
            " JOIN market_snapshots AS s ON s.snapshot_id = d.snapshot_id"
            " WHERE UPPER(s.sport) = 'NBA' AND s.player_id IS NOT NULL AND s.player_id <> ''"
            "   AND s.event_starts_at IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()
    out: list[SettledProp] = []
    for decision_id, starts, selection, wlp, units, pnl in rows:
        parsed = parse_selection(str(selection or ""))
        result = _result(str(wlp or ""))
        try:
            tip = datetime.fromisoformat(str(starts))
        except ValueError:
            continue
        if parsed is None or result is None or tip.tzinfo is None:
            continue
        day = tip.astimezone(ET).date()
        if since is not None and day < since:
            continue
        player, market, side, line = parsed
        out.append(
            SettledProp(
                str(decision_id),
                day,
                player,
                name_key(player),
                market,
                side,
                line,
                result,
                units,
                pnl,
            )
        )
    return out


def tag_props(props: Iterable[SettledProp], summary_conn: sqlite3.Connection) -> list[Tagged]:
    """Attach CTG tags. The newest stored email version per game wins (post-hoc analysis)."""
    rows = summary_conn.execute(
        "SELECT g.game_date, p.name_key, p.team, p.minutes, p.fouls, p.low_minutes,"
        " p.high_minutes, g.garbage_sec, e.received_utc"
        " FROM cts_player AS p"
        " JOIN cts_game AS g ON g.email_id = p.email_id AND g.away = p.away AND g.home = p.home"
        " JOIN cts_email AS e ON e.email_id = p.email_id"
        " ORDER BY e.received_utc"
    ).fetchall()
    latest: dict[tuple[str, str, str], tuple[Any, ...]] = {}
    for day, key, team, minutes, fouls, low, high, garbage, _received in rows:
        latest[(day, key, team)] = (minutes, fouls, low, high, garbage)  # later email wins
    by_player: dict[tuple[str, str], list[tuple[str, tuple[Any, ...]]]] = defaultdict(list)
    for (day, key, team), rec in latest.items():
        by_player[(day, key)].append((team, rec))
    out: list[Tagged] = []
    for prop in props:
        hits = by_player.get((prop.day.isoformat(), prop.key), [])
        if not hits:
            out.append(Tagged(prop, (), None, None))
            continue
        if len(hits) > 1:
            out.append(Tagged(prop, (), None, None, ambiguous=True))
            continue
        team, (minutes, fouls, low, high, garbage) = hits[0]
        tags = [
            tag
            for tag, on in (
                ("low_minutes", bool(low)),
                ("high_minutes", bool(high)),
                ("foul_trouble", int(fouls) >= _FOUL_OUT),
                ("garbage_time", garbage is not None and int(garbage) > 0),
            )
            if on
        ]
        out.append(Tagged(prop, tuple(tags), team, int(minutes)))
    return out


def summarize(tagged: Iterable[Tagged]) -> Summary:
    """Per side, count each tag (a prop with two tags counts under both).

    A player CTG did not list is ``not_listed``; one it listed with no flag is ``listed_no_flag``.
    """
    summary = Summary()
    for t in tagged:
        if t.ambiguous:
            continue
        fallback = "not_listed" if t.team is None else "listed_no_flag"
        for tag in t.tags or (fallback,):
            summary.add(t.prop.side, tag, t.prop.result, t.prop.pnl)
    return summary


def report(tagged: Sequence[Tagged]) -> dict[str, Any]:
    """JSON-ready report. Coverage is stated first so a thin join is not mistaken for a result."""
    summary = summarize(tagged)
    matched = [t for t in tagged if t.team is not None]
    cells = [
        {
            "side": side,
            "tag": tag,
            "n": c["n"],
            "win": c["win"],
            "loss": c["loss"],
            "push": c["push"],
            "pnl": round(summary.pnl[(side, tag)], 4),
        }
        for (side, tag), c in sorted(summary.cells.items())
    ]
    flagged_losses = [
        {
            "decision_id": t.prop.decision_id,
            "day": t.prop.day.isoformat(),
            "player": t.prop.player,
            "bet": f"{t.prop.market} {t.prop.side} {t.prop.line}",
            "tags": list(t.tags),
            "minutes": t.minutes,
        }
        for t in tagged
        if t.prop.result == "loss" and t.tags
    ]
    return {
        "caveat": CAVEAT,
        "settled_props": len(tagged),
        "matched_to_ctg_list": len(matched),
        "ambiguous_name_skipped": sum(1 for t in tagged if t.ambiguous),
        "cells": cells,
        "flagged_losses": flagged_losses,
    }
