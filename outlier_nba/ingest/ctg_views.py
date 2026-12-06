"""Read dated CTG player, on/off and five-man exports from the read-only NBA hub.

Rates remain in displayed units. Only actual values enter features, never position
percentiles. Lineup rates are possession-weighted context, not player box scores.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from outlier_nba.identity import name_key
from outlier_nba.ingest.ctg import ET, season_for
from outlier_nba.ingest.ctg_hubfiles import _file_stamp, num
from outlier_nba.ingest.ctg_players import PlayerRow, parse_players

# CTG team page ids in provider order, independent of the export's claims.
_IDS = {
    code: i
    for i, code in enumerate(
        "ATL BOS BKN CHA CHI CLE DAL DEN DET GSW HOU IND LAC LAL MEM MIA MIL MIN "
        "NOP NYK OKC ORL PHI PHX POR SAC SAS TOR UTA WAS".split(),
        1,
    )
}
_INDIVIDUAL = (
    "offensive_overview",
    "shooting_overall",
    "shooting_frequency",
    "shooting_accuracy",
    "foul_drawing",
    "defense_rebounding",
)
LINEUP_VIEWS = ("four_factors",) + tuple(
    f"{side}_{kind}"
    for side in ("offense", "defense")
    for kind in ("shooting_frequency", "shooting_accuracy", "halfcourt", "transition")
)
PLAYER_VIEWS = _INDIVIDUAL + LINEUP_VIEWS
_POSITIONS = ("PG", "SG", "SF", "PF", "C")
Metrics = dict[str, float]
Views = dict[str, Metrics]


@dataclass(frozen=True)
class PlayerProfile:
    player: PlayerRow
    views: Views
    lineups: Views
    as_of: str
    source_dates: dict[str, str] = field(default_factory=dict)


def _timestamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    return stamp.astimezone(ET) if stamp.tzinfo else stamp.replace(tzinfo=ET)


def _snapshot(paths: list[Path], team: str, page: str, day: date, cutoff: datetime):
    """Find the newest usable page without opening future, prior-season or stale exports."""
    for path in sorted(paths, key=_file_stamp, reverse=True):
        try:
            stamp = date(*_file_stamp(path))
            if not day - timedelta(days=7) <= stamp <= min(day, cutoff.date()):
                continue
            if season_for(stamp) != season_for(day) or path.is_symlink():
                continue
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
            if (
                doc.get("team") != team
                or doc.get("team_id") != _IDS[team]
                or doc.get("page_type") != page
                or str(doc.get("season", season_for(day)))
                not in (season_for(day), season_for(day)[:4])
            ):
                continue
            captured = _timestamp(doc["scraped_at"])
            if captured.date() != stamp or captured > cutoff:
                continue
            scoped = doc.get("season_views", {}).get("regular_season", {})
            if not scoped and "season_views" in doc:
                continue
            tabs = _INDIVIDUAL if page == "players" else LINEUP_VIEWS
            tables = {}
            for tab in tabs:
                rows = (scoped or doc).get(tab, [])
                if not isinstance(rows, list):
                    continue
                if rows and all(_valid(r, team, page, tab, captured) for r in rows):
                    tables[tab] = rows
            if tables and (page != "players" or "offensive_overview" in tables):
                return stamp.isoformat(), tables
        except (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError):
            continue
    return "", {}


def _valid(row: dict, team: str, page: str, tab: str, captured: datetime) -> bool:
    url = urlsplit(row["ctg_source_url"])
    stamp = _timestamp(row.get("ctg_scraped_at", captured.isoformat()))
    return (
        url.hostname == "cleaningtheglass.com"
        and url.path.rstrip("/") == f"/stats/team/{_IDS[team]}/{page}"
        and not url.query
        and row.get("ctg_team", team) == team
        and row.get("ctg_team_id", _IDS[team]) == _IDS[team]
        and row.get("ctg_tab", tab) == tab
        and row.get("ctg_page_type", page) == page
        and row.get("ctg_season_scope", "regular_season") == "regular_season"
        and stamp <= captured
        and captured - stamp < timedelta(days=1)
    )


def _metrics(row: dict[str, Any], tab: str, *, lineup: bool = False) -> Metrics:
    out = {}
    for key, value in row.items():
        if lineup:
            if (
                key in (*_POSITIONS, "Poss")
                or key.startswith(("ctg_", "column_"))
                or "percentile" in key
                or key.endswith(" Rank")
            ):
                continue
            if key in (
                "Rim",
                "ShortMid",
                "LongMid",
                "AllMid",
                "CornerThree",
                "NonCorner",
                "AllThree",
            ):
                prefix = (
                    "Team FG%"
                    if tab.endswith("accuracy")
                    else (
                        "Team Shot Frequency"
                        if tab.startswith("offense")
                        else "Opponent Shot Frequency"
                    )
                )
                key = f"{prefix} {key}"
            key = key.removesuffix(" #") + " #"
        elif not key.endswith(" #") and key not in ("Age", "GP", "GS", "MIN", "MPG", "Exp W"):
            continue
        number = num(value)
        if number is not None and math.isfinite(number):
            out[key] = number
    return out if any(k.endswith(" #") for k in out) else {}


def _members(roster: list[str]) -> dict[str, str]:
    """CTG renders abbreviated names like I.Quic. Accept only unique roster aliases."""
    aliases: dict[str, list[str]] = defaultdict(list)
    for key in roster:
        tokens = key.split()
        if len(tokens) >= 2:
            aliases[tokens[0][0] + tokens[-1][:4]].append(key)
        aliases[key].append(key)
    return {alias: keys[0] for alias, keys in aliases.items() if len(keys) == 1}


def _lineups(tables: dict, roster: list[str]) -> dict[str, Views]:
    aliases = _members(roster)
    result: dict[str, Views] = defaultdict(dict)
    for tab, rows in tables.items():
        sums: defaultdict[str, defaultdict[str, float]] = defaultdict(lambda: defaultdict(float))
        weights: defaultdict[str, defaultdict[str, float]] = defaultdict(lambda: defaultdict(float))
        seen = set()
        for row in rows:
            names = tuple(sorted(name_key(row.get(p)) for p in _POSITIONS))
            poss = num(row.get("Poss"))
            if not poss or not math.isfinite(poss) or poss <= 0 or not names[0]:
                continue
            if len(set(names)) != 5 or names in seen:
                continue
            seen.add(names)
            metrics = _metrics(row, tab, lineup=True)
            if not metrics:
                continue
            for key in {aliases[n] for n in names if n in aliases}:
                for metric, value in metrics.items():
                    sums[key][metric] += value * poss
                    weights[key][metric] += poss
                sums[key]["Poss"] += poss
                weights[key]["Poss"] = 1
        for key, fields in sums.items():
            result[key][tab] = {k: v / weights[key][k] for k, v in fields.items()}
    return result


def load_profiles(
    root: Path,
    slate_date: date | str,
    teams: Iterable[str] | None = None,
    *,
    as_of: datetime | None = None,
) -> dict[str, dict[str, PlayerProfile]]:
    """Read once per slate. Historical dates default to midnight ET before play."""
    day = date.fromisoformat(slate_date) if isinstance(slate_date, str) else slate_date
    now = datetime.now(ET)
    cutoff = now if day >= now.date() else datetime.combine(day, time.min, ET)
    if as_of is not None:
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        requested = as_of.astimezone(ET)
        # A replay's execution timestamp is not evidence of a pre-tip capture.
        # A same-day pregame timestamp can narrow the window explicitly.
        if requested.date() <= day:
            cutoff = min(now, requested)
    output = {}
    for team in sorted(set(teams if teams is not None else _IDS) & _IDS.keys()):
        pages = {}
        dates = {}
        for page in ("players", "onoff", "lineups"):
            paths = [
                p
                for base in ("Current_Matchups/CLEANING_THE_GLASS", "TEAMS")
                for p in (Path(root) / base / team / "CLEANINGdaGLASS").glob(
                    f"{page.upper()}_*.json"
                )
            ]
            stamp, tables = _snapshot(paths, team, page, day, cutoff)
            if stamp:
                pages[page] = tables
                dates[page] = stamp
            elif page == "players":
                break
        if "players" not in pages:
            continue
        try:
            players = parse_players(pages["players"], Path(team), _IDS[team])
        except (ValueError, OverflowError):
            continue
        by_player: dict[str, Views] = defaultdict(dict)
        for tab, rows in {**pages["players"], **pages.get("onoff", {})}.items():
            counts = Counter(name_key(r.get("Player")) for r in rows)
            for row in rows:
                key = name_key(row.get("Player"))
                metrics = _metrics(row, tab)
                if key and counts[key] == 1 and metrics:
                    by_player[key][tab] = metrics
        roster = [name_key(r.get("Player")) for r in pages["players"]["offensive_overview"]]
        contexts = _lineups(pages.get("lineups", {}), roster)
        output[team] = {
            p.key: PlayerProfile(
                p, by_player[p.key], contexts.get(p.key, {}), dates["players"], dates
            )
            for p in players
            if "offensive_overview" in by_player[p.key]
            and 0 < p.mpg <= 60
            and 0 <= p.usage <= 100
            and 0 < p.minutes < math.inf
        }
    return output
