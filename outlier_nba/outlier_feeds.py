"""Shadow record of the Outlier feeds the NBA team run used to ignore.

EV+, Arbitrage, event insights and event lineups are captured once per live run and joined to
each priced team market in a separate bundle file (``team_outlier_shadow.csv``). Nothing reads
them back: pricing, gates, sizing and the shared ledger are unchanged, so the SHADOW evidence
stays continuous. Popular is not captured because every NBA row in it is a player prop, and the
team run prices none.

Every receipt is optional, a payload that is not a JSON object is INVALID, and a client without
the feed methods fails soft. No network access outside :func:`fetch_outlier_feeds`.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import structlog

from outlier_nba.receipts import ReceiptStatus, StageReceipt, receipt

logger = structlog.get_logger("outlier_nba.outlier_feeds")

LEAGUE = "NBA"
# Reference book and weight the Outlier app itself defaults to on its EV+ page.
EV_REFERENCE_BOOKS = ("PS3838",)
EV_REFERENCE_WEIGHTS = (50,)

SHADOW_FIELDS: tuple[str, ...] = (
    "event_id",
    "outcome_id",
    "market_id",
    "selection",
    "line",
    "shadow_status",
    "ev_shin",
    "kelly_shin",
    "ev_multiplicative",
    "fair_american",
    "vig",
    "ev_bet_book",
    "ev_bet_american",
    "ev_offers",
    "arb_percent",
    "insight_hit_rate",
    "insight_split",
    "lineup_home_status",
    "lineup_away_status",
    "inj_home_out",
    "inj_home_uncertain",
    "inj_away_out",
    "inj_away_uncertain",
    "inj_latest_update",
)


@dataclass
class FeedCapture:
    """Compact index for the join, raw payloads for the bundle, optional receipts."""

    feeds: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)
    receipts: list[StageReceipt] = field(default_factory=list)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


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
                for m, v in calc.items()
                if isinstance(v, Mapping)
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
        first = _mapping(splits[0]) if splits else {}
        out[str(row["marketOutcomeId"])] = {
            "text": row.get("text"),
            "hit_rate": row.get("hitRate"),
            "last_n": list(row.get("lastN") or []),
            "split_type": first.get("splitType"),
        }
    return out


def _index_lineups(payload: Mapping[str, Any]) -> dict[str, Any]:
    lineups = _mapping(payload.get("lineups"))
    out: dict[str, Any] = {}
    for side in ("home", "away"):
        entry = _mapping(lineups.get(side))
        players = entry.get("players")
        out[side] = {
            "alias": entry.get("alias"),
            "status": entry.get("status"),
            "n_players": len(players) if isinstance(players, list) else 0,
        }
    return out


OUT_STATUSES = frozenset({"out", "out for season", "injured reserve", "suspended"})
UNCERTAIN_STATUSES = frozenset({"questionable", "doubtful", "day-to-day", "game time decision"})


def _instant(text: Any) -> datetime | None:
    """An ISO timestamp as an aware UTC instant (a naive one is taken as UTC), else None."""
    try:
        parsed = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _latest(*stamps: Any) -> str | None:
    """The latest of several timestamps by instant, returned as written; None if none parse."""
    dated = [(i, str(s)) for s in stamps if (i := _instant(s)) is not None]
    return max(dated)[1] if dated else None


def _injury_summary(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Counts of players ruled out and of uncertain ones, and the newest ``lastUpdated``."""
    out = uncertain = 0
    stamps: list[Any] = []
    for player in payload.get("players") or []:
        injury = _mapping(_mapping(player).get("injury"))
        status = str(injury.get("status") or "").strip().lower()
        out += status in OUT_STATUSES
        uncertain += status in UNCERTAIN_STATUSES
        stamps.append(injury.get("lastUpdated"))
    return {"out": out, "uncertain": uncertain, "latest_update": _latest(*stamps)}


def _league_feed(
    name: str, call: Any, index: Any, raw: dict[str, Any]
) -> tuple[dict[str, Any], StageReceipt]:
    try:
        payload = call()
    except Exception as exc:  # optional feed: record, never raise
        logger.warning("outlier_feed_failed", feed=name, error=str(exc)[:200])
        return {}, receipt(f"outlier_{name}", "FAILED", required=False, reason=str(exc)[:200])
    if not isinstance(payload, dict):
        return {}, receipt(
            f"outlier_{name}",
            "INVALID",
            required=False,
            reason=f"expected a JSON object, got {type(payload).__name__}",
        )
    raw[name] = payload
    indexed = index(payload)
    return indexed, receipt(
        f"outlier_{name}", "OK" if indexed else "EMPTY", required=False, received=len(indexed)
    )


def _event_feed(
    feed: str,
    receipt_name: str,
    call: Any,
    index: Any,
    event_ids: Iterable[str],
    raw: dict[str, Any],
) -> tuple[dict[str, Any], StageReceipt]:
    ids = list(event_ids)
    if not ids:
        return {}, receipt(receipt_name, "EMPTY", required=False, expected=0, received=0)
    merged: dict[str, Any] = {}
    errors: list[str] = []
    invalid = 0
    for event_id in ids:
        try:
            payload = call(event_id)
        except Exception as exc:  # one event (a 404 for a far-future game) must not lose the rest
            errors.append(f"{event_id}: {str(exc)[:120]}")
            continue
        if not isinstance(payload, dict):
            invalid += 1
            continue
        raw.setdefault(feed, {})[event_id] = payload
        merged[event_id] = index(payload)
    ok = len(merged)
    if not ok:
        status: ReceiptStatus = "FAILED" if errors else "INVALID"
        return {}, receipt(
            receipt_name,
            status,
            required=False,
            expected=len(ids),
            received=0,
            errors=errors,
            reason=f"{len(errors)} failed, {invalid} invalid",
        )
    if errors or invalid:
        return merged, receipt(
            receipt_name,
            "INCOMPLETE",
            required=False,
            expected=len(ids),
            received=ok,
            errors=errors,
        )
    return merged, receipt(receipt_name, "OK", required=False, expected=len(ids), received=ok)


def fetch_outlier_feeds(
    client: Any,
    event_ids: Iterable[str],
    *,
    team_ids: Mapping[str, Sequence[str]] | None = None,
) -> FeedCapture:
    """Fetch every feed, each isolated; returns the index, raw payloads and optional receipts.

    ``team_ids`` maps an event id to its ``(home, away)`` Outlier team ids; injuries are fetched
    once per distinct team and summarised per event side.
    """
    ids = [str(e) for e in event_ids]
    raw: dict[str, Any] = {"ev": {}, "arbitrage": {}, "insights": {}, "lineups": {}, "injuries": {}}
    receipts: list[StageReceipt] = []

    ev, r = _league_feed(
        "ev",
        lambda: client.fetch_positive_ev(
            req_books=list(EV_REFERENCE_BOOKS),
            weights=list(EV_REFERENCE_WEIGHTS),
            min_books=1,
            league=LEAGUE,
        ),
        _index_ev,
        raw,
    )
    receipts.append(r)
    arbitrage, r = _league_feed(
        "arbitrage", lambda: client.fetch_arbitrage(league=LEAGUE), _index_arbitrage, raw
    )
    receipts.append(r)
    by_event, r = _event_feed(
        "insights",
        "outlier_insights",
        lambda e: client.fetch_event_insights(e),
        _index_insights,
        ids,
        raw,
    )
    receipts.append(r)
    insight: dict[str, Any] = {}
    for rows in by_event.values():
        insight.update(rows)
    lineups, r = _event_feed(
        "lineups",
        "outlier_lineups",
        lambda e: client.fetch_event_matchup(e),
        _index_lineups,
        ids,
        raw,
    )
    receipts.append(r)
    teams = {str(e): tuple(str(t) for t in pair) for e, pair in (team_ids or {}).items()}
    distinct = sorted({t for pair in teams.values() for t in pair if t})
    by_team, r = _event_feed(
        "injuries",
        "outlier_injuries",
        lambda t: client.fetch_team_injuries(LEAGUE, t),
        _injury_summary,
        distinct,
        raw,
    )
    receipts.append(r)
    injuries: dict[str, Any] = {}
    for event_id, pair in teams.items():
        if len(pair) == 2:
            injuries[event_id] = {"home": by_team.get(pair[0]), "away": by_team.get(pair[1])}
    feeds = {
        "ev": ev,
        "arbitrage": arbitrage,
        "insight": insight,
        "lineups": lineups,
        "injuries": injuries,
    }
    return FeedCapture(feeds=feeds, raw=raw, receipts=receipts)


def shadow_columns(row: Mapping[str, Any], feeds: Mapping[str, Any] | None) -> dict[str, Any]:
    """Flat feed columns for one priced row; blank where a feed has nothing for it."""
    out: dict[str, Any] = {f: "" for f in SHADOW_FIELDS}
    for key in ("event_id", "outcome_id", "market_id", "selection", "line"):
        out[key] = row.get(key, "")
    if feeds is None:
        out["shadow_status"] = "MISSING"
        return out
    out["shadow_status"] = "OK"
    outcome_id = str(row.get("outcome_id") or "")
    ev = _mapping((feeds.get("ev") or {}).get(outcome_id))
    methods = _mapping(ev.get("methods"))
    shin, mult = _mapping(methods.get("SHIN")), _mapping(methods.get("MULTIPLICATIVE"))
    insight = _mapping((feeds.get("insight") or {}).get(outcome_id))
    lineups = _mapping((feeds.get("lineups") or {}).get(str(row.get("event_id") or "")))

    def put(name: str, value: Any) -> None:
        out[name] = "" if value is None else value

    put("ev_shin", shin.get("ev"))
    put("kelly_shin", shin.get("kelly"))
    put("ev_multiplicative", mult.get("ev"))
    put("fair_american", ev.get("fair_american"))
    put("vig", ev.get("vig"))
    put("ev_bet_book", ev.get("bet_book"))
    put("ev_bet_american", ev.get("bet_american"))
    put("ev_offers", ev.get("n_offers"))
    put("arb_percent", _mapping((feeds.get("arbitrage") or {}).get(outcome_id)).get("percent"))
    put("insight_hit_rate", insight.get("hit_rate"))
    put("insight_split", insight.get("split_type"))
    put("lineup_home_status", _mapping(lineups.get("home")).get("status"))
    put("lineup_away_status", _mapping(lineups.get("away")).get("status"))
    inj = _mapping((feeds.get("injuries") or {}).get(str(row.get("event_id") or "")))
    home, away = _mapping(inj.get("home")), _mapping(inj.get("away"))
    put("inj_home_out", home.get("out"))
    put("inj_home_uncertain", home.get("uncertain"))
    put("inj_away_out", away.get("out"))
    put("inj_away_uncertain", away.get("uncertain"))
    put("inj_latest_update", _latest(home.get("latest_update"), away.get("latest_update")))
    return out


def shadow_csv(rows: Sequence[Mapping[str, Any]], feeds: Mapping[str, Any] | None) -> str:
    """One row per priced row, in order, with a fixed header."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(SHADOW_FIELDS), lineterminator="\n")
    writer.writeheader()
    writer.writerows(shadow_columns(row, feeds) for row in rows)
    return buf.getvalue()
