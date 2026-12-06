"""Shadow signal from the Outlier feeds the NFL pipeline used to ignore.

Popular, EV+, Arbitrage, event insights and event matchup are captured once per live run,
reduced to a compact ``outcomeId``-keyed index, and attached to each best-bets candidate as
``shadow.outlier_feeds``. **Nothing here is applied:** the Upgrade B live trial is pre-registered
on the current scoring, so a pick's status, deltas and stake must not depend on these feeds
(design: ``docs/plans/2026-11-29-nfl-outlier-feeds-shadow-design.md``).

Every receipt is optional, so a feed outage can never block publication. A payload that is not a
JSON object, or whose nested shape cannot be read, is INVALID, never a crash. No network access
outside ``fetch_outlier_feeds``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from outlier_nfl.stage_receipts import ReceiptStatus, StageReceipt, receipt

logger = logging.getLogger(__name__)

SHADOW_VERSION = 2
# Same size as best_bets.MOVE_DELTA; duplicated so best_bets can import this module.
SHADOW_EV_DELTA = 0.01
# Reference book and weight the Outlier app itself defaults to on its EV+ page.
EV_REFERENCE_BOOKS = ("PS3838",)
EV_REFERENCE_WEIGHTS = (50,)
EV_MIN_FOR_DELTA = 0.01  # SHIN EV (as a fraction) at or above which would_delta applies
EV_DELTA_METHOD = "SHIN"

FEEDS = ("popular", "ev", "arbitrage", "insight", "matchup")


@dataclass
class FeedCapture:
    """Compact index for the trace, the raw payloads for the run bundle, optional receipts."""

    feeds: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)
    receipts: list[StageReceipt] = field(default_factory=list)


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _index_popular(payload: Mapping[str, Any]) -> dict[str, Any]:
    content = _mapping(payload.get("content")) or payload
    out: dict[str, Any] = {}
    for rank, bet in enumerate(content.get("bets") or [], 1):
        if not isinstance(bet, Mapping) or not bet.get("outcomeId"):
            continue
        activity = _mapping(bet.get("activityCounts"))
        out[str(bet["outcomeId"])] = {
            "unique_users": bet.get("uniqueUsers"),
            "pick_added": activity.get("PICK_ADDED", 0),
            "pick_viewed": activity.get("PICK_VIEWED", 0),
            "rank": rank,
        }
    return out


def _shin_ev(row: Mapping[str, Any]) -> float:
    ev = _mapping(_mapping(row.get("calculatedEV")).get("SHIN")).get("ev")
    return float(ev) if isinstance(ev, (int, float)) and not isinstance(ev, bool) else float("-inf")


def _index_ev(payload: Mapping[str, Any]) -> dict[str, Any]:
    """One entry per outcome: the best offer by SHIN EV.

    Each opportunity is one bettable book's price on an outcome (its ``books`` names that book
    and ``odds`` carries the price and max bet), so an outcome repeats once per book. Keeping the
    last row would depend on feed order; the best offer, with how many books quote it, does not.
    """
    best: dict[str, Mapping[str, Any]] = {}
    offers: dict[str, int] = {}
    for row in payload.get("opportunities") or []:
        if not isinstance(row, Mapping) or not row.get("outcomeId"):
            continue
        key = str(row["outcomeId"])
        offers[key] = offers.get(key, 0) + 1
        if key not in best or _shin_ev(row) > _shin_ev(best[key]):
            best[key] = row
    out: dict[str, Any] = {}
    for key, row in best.items():
        calc = _mapping(row.get("calculatedEV"))
        stats = _mapping(row.get("devigOddsStatistics"))
        price = _mapping(row.get("odds"))
        books = _mapping(row.get("books"))
        out[key] = {
            "methods": {
                str(m): {"ev": v.get("ev"), "kelly": v.get("kelly")}
                for m, v in calc.items() if isinstance(v, Mapping)
            },
            "fair_american": _mapping(row.get("deVigOdds")).get("american"),
            "vig": row.get("vig"),
            "ref_books": list(stats.get("books") or []),
            "bet_book": next(iter(books), None),
            "bet_american": price.get("american"),
            "max_bet": price.get("maxBet"),
            "n_offers": offers[key],
        }
    return out


def _index_arbitrage(payload: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in payload.get("opportunities") or []:
        if not isinstance(row, Mapping):
            continue
        for leg in row.get("bets") or []:
            if isinstance(leg, Mapping) and leg.get("outcomeId"):
                out[str(leg["outcomeId"])] = {"percent": row.get("percent")}
    return out


def _index_insights(payload: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in payload.get("insights") or []:
        if not isinstance(row, Mapping) or not row.get("marketOutcomeId"):
            continue
        splits = row.get("splits") if isinstance(row.get("splits"), list) else []
        first = splits[0] if splits and isinstance(splits[0], Mapping) else {}
        out[str(row["marketOutcomeId"])] = {
            "text": row.get("text"),
            "hit_rate": row.get("hitRate"),
            "last_n": list(row.get("lastN") or []),
            "split_type": first.get("splitType"),
        }
    return out


def _side_stats(side: Any, rows: Any) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    for row in rows or []:
        if isinstance(row, Mapping) and row.get("id"):
            stats[str(row["id"])] = {
                "num": _num(row.get("num")), "min": _num(row.get("compRangeMin")),
                "max": _num(row.get("compRangeMax")), "avg": _num(row.get("compRangeAvg")),
            }
    side = side if isinstance(side, Mapping) else {}
    return {"team_id": side.get("teamId"), "alias": side.get("alias"), "stats": stats}


def _index_matchup(payload: Mapping[str, Any]) -> dict[str, Any]:
    overall = _mapping(_mapping(payload.get("teamComparison")).get("overall"))
    return {
        "home": _side_stats(payload.get("home"), overall.get("home")),
        "away": _side_stats(payload.get("away"), overall.get("away")),
    }


def _league_feed(name: str, call: Any, index: Any, raw: dict[str, Any]) -> tuple[dict[str, Any], StageReceipt]:
    try:
        payload = call()
    except Exception as exc:  # optional feed: record, never raise
        logger.warning("Outlier %s feed failed: %s", name, exc)
        return {}, receipt(f"outlier_{name}", "FAILED", required=False, reason=str(exc)[:200])
    if not isinstance(payload, dict):
        return {}, receipt(f"outlier_{name}", "INVALID", required=False,
                           reason=f"expected a JSON object, got {type(payload).__name__}")
    raw[name] = payload
    try:
        indexed = index(payload)
    except Exception as exc:  # a malformed nested shape is INVALID, never a crash
        logger.warning("Outlier %s feed could not be indexed: %s", name, exc)
        return {}, receipt(f"outlier_{name}", "INVALID", required=False,
                           reason=f"{type(exc).__name__}: {exc}"[:200])
    return indexed, receipt(f"outlier_{name}", "OK" if indexed else "EMPTY", required=False,
                            received=len(indexed))


def _event_feed(
    name: str, call: Any, index: Any, event_ids: Iterable[str], raw: dict[str, Any]
) -> tuple[dict[str, Any], StageReceipt]:
    ids = list(event_ids)
    receipt_name = f"outlier_{name}"
    if not ids:
        return {}, receipt(receipt_name, "EMPTY", required=False, expected=0, received=0)
    merged: dict[str, Any] = {}
    errors: list[str] = []
    invalid = 0
    ok = 0
    for event_id in ids:
        try:
            payload = call(event_id)
        except Exception as exc:  # one event must not lose the others
            errors.append(f"{event_id}: {str(exc)[:120]}")
            continue
        if not isinstance(payload, dict):
            invalid += 1
            continue
        raw.setdefault(name, {})[event_id] = payload
        try:
            merged[event_id] = index(payload)
        except Exception as exc:  # a malformed nested shape is INVALID, never a crash
            logger.warning("Outlier %s feed for %s could not be indexed: %s", name, event_id, exc)
            invalid += 1
            continue
        ok += 1
    if not ok:
        status: ReceiptStatus = "FAILED" if errors else "INVALID"
        return {}, receipt(receipt_name, status, required=False, expected=len(ids), received=0,
                           errors=errors, reason=f"{len(errors)} failed, {invalid} invalid")
    if errors or invalid:
        return merged, receipt(receipt_name, "INCOMPLETE", required=False, expected=len(ids),
                               received=ok, errors=errors)
    return merged, receipt(receipt_name, "OK", required=False, expected=len(ids), received=ok)


def fetch_outlier_feeds(client: Any, event_ids: Iterable[str]) -> FeedCapture:
    """Fetch every feed, each isolated; returns the index, raw payloads and optional receipts."""
    ids = [str(e) for e in event_ids]
    raw: dict[str, Any] = {"popular": {}, "ev": {}, "arbitrage": {}, "insights": {}, "matchup": {}}
    receipts: list[StageReceipt] = []

    popular, r = _league_feed("popular", lambda: client.fetch_popular_bets(), _index_popular, raw)
    receipts.append(r)
    ev, r = _league_feed(
        "ev",
        lambda: client.fetch_positive_ev(
            req_books=list(EV_REFERENCE_BOOKS), weights=list(EV_REFERENCE_WEIGHTS), min_books=1
        ),
        _index_ev, raw,
    )
    receipts.append(r)
    arbitrage, r = _league_feed("arbitrage", lambda: client.fetch_arbitrage(), _index_arbitrage, raw)
    receipts.append(r)

    insights_by_event, r = _event_feed(
        "insights", lambda e: client.fetch_event_insights(e), _index_insights, ids, raw
    )
    receipts.append(r)
    insight: dict[str, Any] = {}
    for rows in insights_by_event.values():
        insight.update(rows)
    matchup, r = _event_feed("matchup", lambda e: client.fetch_event_matchup(e), _index_matchup, ids, raw)
    receipts.append(r)

    feeds = {
        "version": SHADOW_VERSION, "popular": popular, "ev": ev, "arbitrage": arbitrage,
        "insight": insight, "matchup": matchup,
    }
    return FeedCapture(feeds=feeds, raw=raw, receipts=receipts)


def _matchup_for(prop: Mapping[str, Any], feeds: Mapping[str, Any]) -> dict[str, Any] | None:
    entry = (feeds.get("matchup") or {}).get(str(prop.get("event_id") or ""))
    team = str(prop.get("team") or "").upper()
    if not entry or not team:
        return None
    home, away = entry["home"], entry["away"]
    if str(home.get("alias") or "").upper() == team:
        return {"team": home["stats"], "opponent": away["stats"]}
    if str(away.get("alias") or "").upper() == team:
        return {"team": away["stats"], "opponent": home["stats"]}
    return None


def shadow_for(prop: Mapping[str, Any], feeds: Mapping[str, Any] | None) -> dict[str, Any]:
    """What the feeds say about one candidate. Recorded only: ``applied`` is always False."""
    if feeds is None:
        return {"version": SHADOW_VERSION, "status": "MISSING", "applied": False,
                "would_delta": 0.0, "popular": None, "ev": None, "arbitrage": None,
                "insight": None, "matchup": None}
    outcome_id = str(prop.get("outcome_id") or "")
    ev = (feeds.get("ev") or {}).get(outcome_id)
    shin = ((ev or {}).get("methods") or {}).get(EV_DELTA_METHOD) or {}
    shin_ev = _num(shin.get("ev"))
    would = SHADOW_EV_DELTA if shin_ev is not None and shin_ev >= EV_MIN_FOR_DELTA else 0.0
    return {
        "version": SHADOW_VERSION, "status": "OK", "applied": False, "would_delta": would,
        "popular": (feeds.get("popular") or {}).get(outcome_id),
        "ev": ev,
        "arbitrage": (feeds.get("arbitrage") or {}).get(outcome_id),
        "insight": (feeds.get("insight") or {}).get(outcome_id),
        "matchup": _matchup_for(prop, feeds),
    }
