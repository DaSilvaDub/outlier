"""Last-3-game usage and production surge scanner for NBA player props.

Compares each player's last 3 games (L3) against their prior games in the
loaded history across minutes (usage proxy) and box-score production
(PTS, REB, AST, 3PM, PRA, PR, PA, RA). No minimum threshold is enforced:
every positive L3 jump is captured, scored, and optionally joined to Outlier's
``playerProps`` feed (current OVER line, best book/odds, and L5/L10/season
hit rates) to highlight market lag.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from statistics import mean
from typing import Any

from outlier_nba.identity import name_key
from outlier_nba.ingest.player_logs import PlayerGame

RECENT_GAMES = 3

# (metric_label, outlier_market, getter_fn)
_METRIC_SPECS: tuple[tuple[str, str, Any], ...] = (
    ("MIN", "MIN", lambda g: g.minutes),
    ("PTS", "PTS", lambda g: float(g.pts)),
    ("REB", "REB", lambda g: float(g.reb)),
    ("AST", "AST", lambda g: float(g.ast)),
    ("3PM", "3PTS", lambda g: float(g.fg3m)),
    ("PRA", "PRA", lambda g: float(g.pts + g.reb + g.ast)),
    ("PR", "PR", lambda g: float(g.pts + g.reb)),
    ("PA", "PA", lambda g: float(g.pts + g.ast)),
    ("RA", "RA", lambda g: float(g.reb + g.ast)),
)

_MARKET_ALIASES = {
    "3PM": "3PTS",
    "3PT": "3PTS",
    "3PTS": "3PTS",
    "THREE_POINTERS": "3PTS",
    "THREES": "3PTS",
    "POINTS": "PTS",
    "PTS": "PTS",
    "REBOUNDS": "REB",
    "REB": "REB",
    "ASSISTS": "AST",
    "AST": "AST",
    "POINTS_REBOUNDS_ASSISTS": "PRA",
    "PRA": "PRA",
    "PR": "PR",
    "PA": "PA",
    "RA": "RA",
}


def _canonical_market(raw: Any) -> str:
    token = str(raw or "").strip().upper()
    return _MARKET_ALIASES.get(token, token)


def _pct_jump(l3: float, prior: float) -> float:
    if prior > 0:
        return round((l3 - prior) / prior, 4)
    return 1.0 if l3 > 0 else 0.0


def _coerce_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def _index_outlier_props(outlier_props: Any) -> dict[tuple[str, str], dict[str, Any]]:
    """Normalize raw Outlier playerProps dict or OutcomeRecord list into (name_key, market) -> info."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    if not outlier_props:
        return out

    items: Iterable[Any]
    if isinstance(outlier_props, Mapping):
        if "games" in outlier_props and isinstance(outlier_props["games"], Mapping):
            extracted: list[dict[str, Any]] = []
            for game_entry in outlier_props["games"].values():
                if not isinstance(game_entry, Mapping):
                    continue
                pp = game_entry.get("PLAYER_PROP")
                if not isinstance(pp, Mapping):
                    continue
                for pair in pp.get("price_pairs") or ():
                    if not isinstance(pair, Mapping):
                        continue
                    over = (pair.get("sides") or {}).get("OVER") if isinstance(pair.get("sides"), Mapping) else None
                    if not isinstance(over, Mapping) or over.get("odds") is None:
                        continue
                    extracted.append({
                        "player": pair.get("player"),
                        "market": pair.get("market"),
                        "side": "OVER",
                        "line": pair.get("line"),
                        "books": {str(pair.get("book") or ""): {"american": over["odds"]}},
                        "primary": True,
                    })
            items = extracted
        else:
            items = outlier_props.get("props") or outlier_props.get("records") or ()
    else:
        items = outlier_props

    for item in items:
        if isinstance(item, Mapping):
            # Raw Outlier playerProps item shape
            raw_player = item.get("player")
            player_obj = raw_player if isinstance(raw_player, Mapping) else {}
            player_name = (
                player_obj.get("name")
                or item.get("playerName")
                or item.get("player")
                or ""
            )
            market = _canonical_market(
                item.get("market") or item.get("marketType") or item.get("statType")
            )
            side = str(item.get("side") or item.get("position") or "OVER").upper()
            if side != "OVER":
                continue
            line = _coerce_float(item.get("line") or item.get("point"))
            if not player_name or not market or line is None:
                continue
            raw_stats = item.get("stats")
            stats = raw_stats if isinstance(raw_stats, Mapping) else {}
            quotes = item.get("books") or item.get("quotes") or ()
            best_book, best_odds = None, None
            if isinstance(quotes, Mapping):
                for book, q in quotes.items():
                    odds = _coerce_float(q.get("american") if isinstance(q, Mapping) else q)
                    if odds is not None and (best_odds is None or odds > best_odds):
                        best_book, best_odds = str(book), int(odds)
            elif isinstance(quotes, Sequence) and not isinstance(quotes, (str, bytes)):
                for q in quotes:
                    if isinstance(q, tuple) and len(q) == 2:
                        if best_odds is None or q[1] > best_odds:
                            best_book, best_odds = str(q[0]), int(q[1])
            key = (name_key(str(player_name)), market)
            is_primary = bool(item.get("primary", True))
            if key not in out or (is_primary and not out[key].get("primary")):
                out[key] = {
                    "line": line,
                    "book": best_book,
                    "odds": best_odds,
                    "l5_hit_rate": _coerce_float(stats.get("l5")),
                    "l10_hit_rate": _coerce_float(stats.get("l10")),
                    "season_hit_rate": _coerce_float(
                        stats.get("curSeason") if stats.get("curSeason") is not None else stats.get("season")
                    ),
                    "primary": is_primary,
                }
        else:
            # OutcomeRecord shape from outlier_nba.ingest.outlier
            side = str(getattr(item, "side", "") or "").upper()
            if side != "OVER":
                continue
            player_name = getattr(item, "player", None) or ""
            market = _canonical_market(getattr(item, "market", ""))
            line = _coerce_float(getattr(item, "line", None))
            if not player_name or not market or line is None:
                continue
            quotes = getattr(item, "quotes", ()) or ()
            best_book, best_odds = None, None
            for book, odds in quotes:
                if best_odds is None or odds > best_odds:
                    best_book, best_odds = str(book), int(odds)
            key = (name_key(str(player_name)), market)
            is_primary = bool(getattr(item, "primary", True))
            if key not in out or (is_primary and not out[key].get("primary")):
                out[key] = {
                    "line": line,
                    "book": best_book,
                    "odds": best_odds,
                    "l5_hit_rate": None,
                    "l10_hit_rate": None,
                    "season_hit_rate": None,
                    "primary": is_primary,
                }
    return out


def scan_player_surges(
    histories: Iterable[Sequence[PlayerGame]],
    *,
    outlier_props: Any = None,
    slate_teams: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Scan NBA player histories for any positive last-3-game usage/production jump.

    ``histories`` is an iterable of chronological ``PlayerGame`` sequences
    (oldest first). Players with fewer than ``RECENT_GAMES + 1`` games are skipped.
    """
    props_index = _index_outlier_props(outlier_props)
    surges: list[dict[str, Any]] = []

    for history in histories:
        if len(history) < RECENT_GAMES + 1:
            continue
        last = history[-1]
        if slate_teams is not None and last.team not in slate_teams:
            continue
        l3 = history[-RECENT_GAMES:]
        prior = history[:-RECENT_GAMES]

        jumps: list[dict[str, Any]] = []
        best_market = "PTS"
        best_rel = 0.0
        l3_by_market: dict[str, tuple[float, list[float]]] = {}

        for label, market, getter in _METRIC_SPECS:
            l3_vals = [float(getter(g)) for g in l3]
            pr_vals = [float(getter(g)) for g in prior]
            l3_avg = round(mean(l3_vals), 2)
            pr_avg = round(mean(pr_vals), 2)
            delta = round(l3_avg - pr_avg, 2)
            l3_by_market[market] = (l3_avg, l3_vals)
            if delta <= 0:
                continue
            rel = _pct_jump(l3_avg, pr_avg)
            jumps.append({
                "metric": label,
                "market": market,
                "l3": l3_avg,
                "prior": pr_avg,
                "delta": delta,
                "pct_jump": rel,
            })
            if market != "MIN" and rel > best_rel:
                best_rel = rel
                best_market = market

        if not jumps:
            continue

        # Prefer matching an Outlier OVER prop on the strongest surging production market
        # (falling back to PTS, PRA, REB, AST, 3PTS if available).
        pkey = name_key(last.name)
        matched_market = None
        matched_prop = None
        ordered_markets = [best_market] + [
            m for m in ("PTS", "PRA", "PR", "PA", "REB", "AST", "3PTS", "RA") if m != best_market
        ]
        for mkt in ordered_markets:
            if (pkey, mkt) in props_index:
                matched_market = mkt
                matched_prop = props_index[(pkey, mkt)]
                break

        target_mkt = matched_market or best_market
        l3_for_mkt, l3_vals = l3_by_market.get(target_mkt, (0.0, []))
        line = matched_prop["line"] if matched_prop else None
        l3_vs_line = round(l3_for_mkt - line, 2) if line is not None else None
        l3_hits = (
            f"{sum(1 for v in l3_vals if v > line)}/{len(l3_vals)}"
            if (line is not None and l3_vals)
            else None
        )

        surge_score = round(
            sum(j["pct_jump"] for j in jumps)
            + (0.5 if (l3_vs_line is not None and l3_vs_line > 0) else 0.0),
            4,
        )

        surges.append({
            "team": last.team,
            "player": last.name,
            "player_id": last.player_id,
            "games": len(history),
            "last_game": last.game_date,
            "best_market": target_mkt,
            "jumps": jumps,
            "surge_score": surge_score,
            "outlier_line": line,
            "outlier_book": matched_prop["book"] if matched_prop else None,
            "outlier_odds": matched_prop["odds"] if matched_prop else None,
            "l5_hit_rate": matched_prop["l5_hit_rate"] if matched_prop else None,
            "season_hit_rate": matched_prop["season_hit_rate"] if matched_prop else None,
            "l3_for_market": l3_for_mkt,
            "l3_vs_line": l3_vs_line,
            "l3_hits": l3_hits,
        })

    surges.sort(key=lambda s: (-s["surge_score"], s["team"], s["player"]))
    return surges


def render_l3_surges(surges: Sequence[Mapping[str, Any]], *, limit: int = 25) -> list[str]:
    """Render a markdown section for last-3-game NBA usage and production surges."""
    if not surges:
        return []
    lines = [
        "",
        "## Last 3 Games — Usage & Production Surges (L3 vs Prior)",
        "",
        "| Team | Player | Market | L3 vs Prior Jumps | Outlier Line | L3 Avg (Hits) | L5 / Season Hit% |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in surges[:limit]:
        jump_str = "; ".join(
            f"{j['metric']} {j['prior']:.1f}->{j['l3']:.1f} ({j['delta']:+.1f})"
            for j in (s.get("jumps") or ())[:3]
        )
        line = s.get("outlier_line")
        if line is not None:
            odds = s.get("outlier_odds")
            book = s.get("outlier_book")
            odds_str = f" ({odds:+d}" + (f" {book})" if book else ")") if odds is not None else ""
            line_str = f"O {line}{odds_str}"
            l3_str = f"{s['l3_for_market']:.1f} ({s['l3_hits']})" if s.get("l3_hits") else f"{s['l3_for_market']:.1f}"
        else:
            line_str = "—"
            l3_str = f"{s['l3_for_market']:.1f}" if s.get("l3_for_market") is not None else "—"
        l5_hr = s.get("l5_hit_rate")
        ssn_hr = s.get("season_hit_rate")
        hr_str = (
            f"{l5_hr:.0%} / {ssn_hr:.0%}"
            if (l5_hr is not None and ssn_hr is not None)
            else (f"{l5_hr:.0%}" if l5_hr is not None else "—")
        )
        lines.append(
            f"| {s['team']} | {s['player']} | `{s['best_market']}` | {jump_str} | {line_str} | {l3_str} | {hr_str} |"
        )
    return lines
