"""Outlier-first, per-event NBA pregame price capture for the slate report."""

from __future__ import annotations

import math
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime
from typing import Any, Callable

from outlier_nba.identity import resolve_team
from outlier_nba.ingest.espn_slate import BookLines, SlateGame, TeamTotalLine, parse_american
from outlier_nba.ingest.outlier import FULL_GAME_LABELS, NbaClient, open_events, session_client
from outlier_nba.run_context import event_tip_utc
from outlier_scrapers.api import OutlierApiClient, OutlierApiError

BOOKS = {
    "DRAFTKINGS": "DraftKings",
    "FANDUEL": "FanDuel",
    "BETMGM": "BetMGM",
    "CAESARS": "Caesars",
    "FANATICS": "Fanatics",
    "BETRIVERS": "BetRivers",
    "HARDROCK": "Hard Rock Bet",
    "BET365": "bet365",
}
GAME_SIDES = {"MONEYLINE": ("HOME", "AWAY"), "SPREAD": ("HOME", "AWAY"), "TOTAL": ("OVER", "UNDER")}
PROP_TYPES = {
    "POINTS",
    "REBOUNDS",
    "ASSISTS",
    "THREE_POINTERS",
    "POINTS_REBOUNDS_ASSISTS",
    "BLOCKS",
    "STEALS",
}
_CAPTURE_ERRORS = (OutlierApiError, OSError, ValueError, TypeError)


def _client() -> OutlierApiClient:
    """Use the installed session when a linked worktree has no session of its own."""
    return session_client(timeout=8, max_retries=1)


def _full_game(market: dict[str, Any], event_id: str) -> bool:
    return (
        market.get("eventId") == event_id
        and market.get("isActive") is True
        and market.get("includeOvertime") is not False
        and not market.get("periods")
        and str(market.get("periodLabel") or "").strip().upper() in FULL_GAME_LABELS
    )


def _pairs(market: dict[str, Any], sides: tuple[str, str]) -> list[dict[str, Any]]:
    """Pair primary prices from one book at the same line, in home orientation."""
    proposition = market["proposition"]
    grouped: dict[tuple[str, float], dict[str, dict[str, Any]]] = defaultdict(dict)
    conflicts: set[tuple[str, float]] = set()
    for outcome in market.get("outcomes") or []:
        if not isinstance(outcome, dict):
            continue
        side = outcome.get("position")
        if side not in sides or outcome.get("primary") is not True:
            continue
        try:
            line = 0.0 if proposition == "MONEYLINE" else float(outcome["line"])
        except (KeyError, ValueError, TypeError):
            continue
        if not math.isfinite(line) or (side in ("OVER", "UNDER") and line < 0):
            continue
        if proposition == "SPREAD" and side == "AWAY":
            line = -line
        for quote in outcome.get("odds") or []:
            if not isinstance(quote, dict):
                continue
            book = quote.get("book")
            price = parse_american(quote.get("american"))
            if book not in BOOKS or price is None:
                continue
            key = book, line
            observation = {
                "odds": price,
                "outcome_id": outcome.get("outcomeId"),
                "book_identifiers": quote.get("identifier"),
                "quote_timestamp": quote.get("updatedAt"),
            }
            if side in grouped[key] and grouped[key][side] != observation:
                conflicts.add(key)
            grouped[key][side] = observation
    return [
        {"book": book, "line": line, "sides": prices}
        for (book, line), prices in grouped.items()
        if (book, line) not in conflicts and set(prices) == set(sides)
    ]


def _one_line(*groups: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    if any(len(group) != 1 for group in groups):
        return None
    return [group[0] for group in groups]


def _all_game_lines(
    markets: list[dict[str, Any]],
    event_id: str,
    captured: datetime,
) -> tuple[list[BookLines], dict[str, list[dict[str, Any]]]]:
    """Return a ``BookLines`` for every book in ``BOOKS`` with a complete 3-market board."""
    pairs: dict[str, list[dict[str, Any]]] = {name: [] for name in GAME_SIDES}
    for market in markets:
        name = market.get("proposition")
        if name in GAME_SIDES and _full_game(market, event_id) and market.get("propType") != "ALT":
            pairs[name].extend(
                pair | {"market_id": market.get("marketId")}
                for pair in _pairs(market, GAME_SIDES[name])
            )
    boards: list[BookLines] = []
    for book, label in BOOKS.items():
        chosen = _one_line(
            *([q for q in pairs[market] if q["book"] == book] for market in GAME_SIDES)
        )
        if chosen is None:
            continue
        ml, spread, total = chosen
        boards.append(
            BookLines(
                label,
                ml["sides"]["HOME"]["odds"],
                ml["sides"]["AWAY"]["odds"],
                spread["line"],
                spread["sides"]["HOME"]["odds"],
                spread["sides"]["AWAY"]["odds"],
                total["line"],
                total["sides"]["OVER"]["odds"],
                total["sides"]["UNDER"]["odds"],
                source="Outlier",
                captured_at=captured.isoformat(),
            )
        )
    return boards, pairs


def _game_lines(
    markets: list[dict[str, Any]],
    event_id: str,
    captured: datetime,
) -> tuple[BookLines | None, dict[str, list[dict[str, Any]]]]:
    boards, pairs = _all_game_lines(markets, event_id, captured)
    return (boards[0] if boards else None), pairs


def _team_total_lines(
    markets: list[dict[str, Any]],
    event_id: str,
    home_team_id: str | None,
    away_team_id: str | None,
    captured: datetime,
) -> tuple[list[TeamTotalLine], list[dict[str, Any]]]:
    """Extract full-game POINTS team total lines for HOME and AWAY across ``BOOKS``."""
    raw_pairs: list[dict[str, Any]] = []
    for market in markets:
        if (
            market.get("proposition") != "POINTS"
            or market.get("propType") != "TOTAL"
            or not _full_game(market, event_id)
        ):
            continue
        tid = str(market.get("teamId") or "")
        team_side = "HOME" if tid and tid == home_team_id else "AWAY" if tid and tid == away_team_id else None
        if team_side is None:
            continue
        for pair in _pairs(market, ("OVER", "UNDER")):
            raw_pairs.append(pair | {"market_id": market.get("marketId"), "team_side": team_side})
    ordered: list[TeamTotalLine] = []
    for book, label in BOOKS.items():
        for side in ("HOME", "AWAY"):
            quotes = [q for q in raw_pairs if q["book"] == book and q["team_side"] == side]
            chosen = _one_line(quotes)
            if chosen is None:
                continue
            pair = chosen[0]
            ordered.append(
                TeamTotalLine(
                    label,
                    side,
                    pair["line"],
                    pair["sides"]["OVER"]["odds"],
                    pair["sides"]["UNDER"]["odds"],
                    source="Outlier",
                    captured_at=captured.isoformat(),
                )
            )
    return ordered, raw_pairs


def _prop_lines(markets: list[dict[str, Any]], event_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for market in markets:
        category = market.get("proposition")
        if (
            category not in PROP_TYPES
            or market.get("propType") != "TOTAL"
            or not _full_game(market, event_id)
        ):
            continue
        player = market.get("player") or {}
        if not player.get("playerId") or not player.get("fullName"):
            continue
        rows.extend(
            pair
            | {
                "market_id": market.get("marketId"),
                "market": category,
                "player": player["fullName"],
                "player_id": player["playerId"],
                "team_id": player.get("teamId"),
            }
            for pair in _pairs(market, ("OVER", "UNDER"))
        )
    return rows


def capture(
    games: list[SlateGame],
    *,
    clock: Callable[[], datetime],
    client: NbaClient | None = None,
) -> tuple[list[SlateGame], dict[str, Any]]:
    """Capture promptly, using ESPN for the schedule and as the same-book game-line fallback."""
    start = clock()
    eligible = sorted((g for g in games if g.scheduled and g.tip > start), key=lambda g: g.tip)
    audit: dict[str, Any] = {"started_at": start.isoformat(), "games": {}}
    for game in eligible:
        audit["games"][game.event_id] = {
            "selected_source": game.lines.source if game.lines else None,
            "tip": game.tip.isoformat(),
            "espn_prices": asdict(game.lines) if game.lines else None,
        }
    if not eligible:
        return games, audit
    try:
        client = client if client is not None else _client()
        schedule = client.fetch_schedule("NBA")
        if not isinstance(schedule, dict) or not isinstance(schedule.get("events"), list):
            audit["outlier_error"] = "invalid_schedule"
            return games, audit
        events = open_events(schedule, start)
    except _CAPTURE_ERRORS as exc:
        audit["outlier_error"] = type(exc).__name__
        return games, audit

    wanted = {(g.away, g.home, g.tip): g for g in eligible}
    matches: dict[str, set[str]] = defaultdict(set)
    event_teams: dict[str, tuple[str | None, str | None]] = {}
    for event in events:
        away_team, home_team = event.get("away"), event.get("home")
        if not isinstance(away_team, dict) or not isinstance(home_team, dict):
            continue
        away = resolve_team(away_team.get("alias"))
        home = resolve_team(home_team.get("alias"))
        tip = event_tip_utc(event)
        if away is None or home is None or tip is None:
            continue
        matched_game = wanted.get((away, home, tip))
        key = event.get("eventId") or event.get("id")
        if matched_game is not None and key:
            matches[matched_game.event_id].add(str(key))
            event_teams[str(key)] = (
                str(home_team.get("teamId") or "") or None,
                str(away_team.get("teamId") or "") or None,
            )

    def fetch(event_id: str, kind: str) -> tuple[list[dict[str, Any]], datetime, str | None]:
        try:
            payload = client.fetch_event_markets(event_id, kind)
            rows = payload.get("markets") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                return [], clock(), "invalid_payload"
            return [row for row in rows if isinstance(row, dict)], clock(), None
        except _CAPTURE_ERRORS as exc:
            return [], clock(), type(exc).__name__

    selected: dict[str, list[BookLines]] = {}
    selected_tt: dict[str, list[TeamTotalLine]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = {}
        for game in eligible:
            row = audit["games"][game.event_id]
            ids = matches[game.event_id]
            if len(ids) != 1:
                row["outlier_error"] = "ambiguous_schedule_match" if ids else "no_schedule_match"
                continue
            key = next(iter(ids))
            row["outlier_event_id"] = key
            pending[game.event_id] = (
                game,
                key,
                {
                    kind: pool.submit(fetch, key, kind)
                    for kind in ("GAMELINE", "PLAYER_PROP", "TEAM_PROP")
                },
            )
        for game, key, requests in pending.values():
            row = audit["games"][game.event_id]
            for kind, request in requests.items():
                markets, completed, error = request.result()
                stage: dict[str, Any] = {"captured_at": completed.isoformat()}
                row[kind] = stage
                if error or completed >= game.tip:
                    stage["error"] = error or "capture_at_or_after_tip"
                    continue
                if kind == "GAMELINE":
                    boards, pairs = _all_game_lines(markets, key, completed)
                    stage["price_pairs"] = pairs
                    if boards:
                        selected[game.event_id] = boards
                        row["selected_source"] = boards[0].source
                        row["books_captured"] = [b.book for b in boards]
                    else:
                        stage["error"] = "no_complete_same_book_board"
                elif kind == "TEAM_PROP":
                    h_id, a_id = event_teams.get(key, (None, None))
                    tt_lines, tt_pairs = _team_total_lines(markets, key, h_id, a_id, completed)
                    stage["price_pairs"] = tt_pairs
                    if tt_lines:
                        selected_tt[game.event_id] = tt_lines
                else:
                    stage["price_pairs"] = _prop_lines(markets, key)
    return [
        replace(
            g,
            lines=selected[g.event_id][0] if g.event_id in selected else g.lines,
            all_lines=tuple(selected[g.event_id]) if g.event_id in selected else g.all_lines,
            team_totals=tuple(selected_tt.get(g.event_id, ())) or g.team_totals,
        )
        for g in games
    ], audit
