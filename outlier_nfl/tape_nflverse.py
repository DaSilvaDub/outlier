"""Build the prior-week matchup tape from nflverse box scores.

The matchup engine (``outlier_nfl.matchup``) grades each unit from
``data/NFL/tape/prior_week.json``. This module rebuilds that file from
nflverse's public release assets instead of hand-entered numbers:

- ``stats_team/stats_team_week_<season>.csv``: per-game team box stats
  (derived from official NFL play-by-play).
- ``nfldata/data/games.csv``: game dates and final scores.

Each team row is the per-game average over every completed game before the
cutoff date, so a slate never sees its own results. ``pass_yards`` is gross
passing yards, matching the convention the engine thresholds were tuned on.
Role fields (``qb``, ``rb1``, ``te``, ``wr_slot``, ``wr_deep``) come from the
latest nflverse depth chart on or before the slate date, skipping players
listed Out/Doubtful on that week's injury report; roles already in the tape
only fill gaps. The inactive list is stored under ``inactive`` so the pipeline
can keep those players out of matchup signals. Inactives who held a first-string
defensive spot on a recent depth chart are stored per team under
``defensive_starters_out`` for the matchup engine's defensive-injury boost.

Two league-relative grades are added:

- ``pass_rush`` from PFR pressures per opponent dropback,
  ``62 + 15 * z`` (the engine's ``STRONG_PASS_RUSH_GRADE`` 70 is about the top
  30% of defenses); as an explicit grade it overrides the sacks fallback;
- ``qb_grade`` from the listed starter's play-weighted ESPN QBR,
  ``70 + 12 * z``. Informational: the weak-QB gate on the pass-rush signal was
  removed after a backtest showed it added nothing.

The raw ``pressure_rate`` and ``qbr`` are kept alongside for auditing. Teams
without data keep the engine's sack / pass-yard proxies.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import re
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from outlier_nfl.config import normalize_team
from outlier_nfl.utils import atomic_write_bytes, atomic_write_text, file_lock

logger = logging.getLogger(__name__)

NFLVERSE_RELEASES = "https://github.com/nflverse/nflverse-data/releases/download"
TEAM_WEEK_URL = NFLVERSE_RELEASES + "/stats_team/stats_team_week_{season}.csv"
# The nflverse-data ``schedules/games.csv`` release asset 404s; nflverse serves
# the same schedule file (same columns) from the nfldata repo.
SCHEDULES_URL = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"
DEPTH_CHART_URL = NFLVERSE_RELEASES + "/depth_charts/depth_charts_{season}.csv"
INJURIES_URL = NFLVERSE_RELEASES + "/injuries/injuries_{season}.csv"
WEEKLY_ROSTER_URL = NFLVERSE_RELEASES + "/weekly_rosters/roster_weekly_{season}.csv"
PFR_DEF_URL = NFLVERSE_RELEASES + "/pfr_advstats/advstats_week_def_{season}.csv"
QBR_URL = NFLVERSE_RELEASES + "/espn_data/qbr_week_level.csv"

PASS_RUSH_BASE, PASS_RUSH_PER_SD = 62.0, 15.0
QB_GRADE_BASE, QB_GRADE_PER_SD = 70.0, 12.0
MIN_QB_PLAYS = 20

INACTIVE_STATUSES: tuple[str, ...] = ("Out", "Doubtful")
ACTIVE_ROSTER_STATUSES: frozenset[str] = frozenset({"ACT"})
# nflverse depth-chart pos_slot values for wide receivers: 1/2 outside (X/Z), 8 slot.
OUTSIDE_WR_SLOTS = {"1", "2"}
SLOT_WR_SLOTS = {"8"}
# nflverse (ESPN) defensive depth-chart groups are "Base 4-3 D" / "Base 3-4 D".
DEFENSIVE_POS_GRP_SUFFIX = " D"
# A ruled-out starter is often demoted on the next chart, so look back this far
# for the rank-1 spot; older starts no longer describe the current lineup.
DEF_STARTER_LOOKBACK_DAYS = 14
_SUFFIX_RE = re.compile(r"\b(jr|sr|ii|iii|iv|v)\b")

TAPE_NUMERIC_FIELDS: tuple[str, ...] = (
    "rush_yards",
    "pass_yards",
    "points",
    "opp_rush_yards_allowed",
    "opp_pass_yards_allowed",
    "opp_points_allowed",
    "sacks",
)
ROLE_FIELDS: tuple[str, ...] = ("qb", "rb1", "te", "wr_slot", "wr_deep")


def fetch_bytes(url: str, timeout: float = 60.0) -> bytes:
    """Download a release asset over https (GitHub redirects are followed by urlopen)."""
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-https URL: {url!r}")
    req = Request(url, headers={"User-Agent": "outlier-nfl-tape/1.0"})  # nosec B310 - https only
    with urlopen(req, timeout=timeout) as resp:  # noqa: S310  # nosec B310 - https only
        return resp.read()


def parse_csv_bytes(data: bytes) -> list[dict[str, str]]:
    """Parse CSV bytes, transparently gunzipping ``.csv.gz`` payloads."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


def fetch_csv(url: str, timeout: float = 60.0) -> list[dict[str, str]]:
    """Download and parse a CSV (or gzipped CSV) release asset."""
    return parse_csv_bytes(fetch_bytes(url, timeout))


def _num(value: Any) -> float:
    if value in (None, "", "NA"):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _team(code: Any) -> str:
    raw = str(code or "").strip().upper()
    return normalize_team(raw) or raw


TEAM_ROW_COLUMNS: tuple[str, ...] = ("game_id", "team", "opponent_team", "season_type", "week")
GAME_ROW_COLUMNS: tuple[str, ...] = (
    "game_id", "season", "game_type", "gameday", "home_team", "away_team",
    "home_score", "away_score",
)


class TapeSchemaError(ValueError):
    """An nflverse table is missing columns the tape needs (F26)."""


def _require_columns(rows: list[Mapping[str, str]], required: Iterable[str], label: str) -> None:
    if not rows:
        return
    missing = [c for c in required if c not in rows[0]]
    if missing:
        raise TapeSchemaError(f"{label}: missing required columns {missing}")


def _unique_team_games(
    rows: Iterable[Mapping[str, str]],
) -> dict[tuple[str, str], Mapping[str, str]]:
    """One row per ``(game_id, team)`` (F26).

    Identical repeats are dropped with a logged count. A key whose copies
    disagree cannot be resolved, so that whole game is dropped for both teams.
    """
    groups: dict[tuple[str, str], list[Mapping[str, str]]] = defaultdict(list)
    for r in rows:
        groups[(str(r["game_id"]), str(r["team"]))].append(r)
    conflicted = {
        gid for (gid, _t), versions in groups.items()
        if len({tuple(sorted(v.items())) for v in versions}) > 1
    }
    identical = sum(len(v) - 1 for (gid, _t), v in groups.items() if gid not in conflicted)
    if identical:
        logger.warning("Dropped %d identical duplicate team-game row(s)", identical)
    for gid in sorted(conflicted):
        logger.warning("Dropping game %s: conflicting duplicate team-game rows", gid)
    return {k: v[0] for k, v in groups.items() if k[0] not in conflicted}


def build_per_game(
    team_rows: Iterable[Mapping[str, str]],
    game_rows: Iterable[Mapping[str, str]],
    season: int,
    before: date | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Join team box rows with their opponent's row and the final score.

    Only regular-season games of ``season`` with a final score are kept, and
    when ``before`` is set only games played strictly before that date.
    """
    game_rows = list(game_rows)
    team_rows = list(team_rows)
    if team_rows:  # the games table is only joined when there are team rows
        _require_columns(game_rows, GAME_ROW_COLUMNS, "nflverse games")
    games: dict[str, Mapping[str, str]] = {}
    for g in game_rows:
        if str(g.get("season")) != str(season) or g.get("game_type") != "REG":
            continue
        if g.get("home_score") in (None, "", "NA") or g.get("away_score") in (None, "", "NA"):
            continue
        if before is not None:
            try:
                if date.fromisoformat(str(g.get("gameday"))) >= before:
                    continue
            except ValueError:
                continue
        games[str(g["game_id"])] = g

    _require_columns(team_rows, TEAM_ROW_COLUMNS, "nflverse team stats")
    candidates = [
        r
        for r in team_rows
        if r.get("season_type") == "REG" and str(r.get("game_id")) in games
    ]
    by_key = _unique_team_games(candidates)
    rows = list(by_key.values())

    per_game: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        game = games[str(r["game_id"])]
        opp = by_key.get((str(r["game_id"]), str(r["opponent_team"])))
        if opp is None:
            logger.warning("Missing opponent row for %s in %s", r["team"], r["game_id"])
            continue
        if str(opp.get("opponent_team")) != str(r["team"]) or str(r["team"]) not in (
            str(game.get("home_team")), str(game.get("away_team"))
        ):
            logger.warning("Asymmetric team-game rows for %s in %s", r["team"], r["game_id"])
            continue
        is_home = game.get("home_team") == r["team"]
        points = _num(game["home_score"] if is_home else game["away_score"])
        opp_points = _num(game["away_score"] if is_home else game["home_score"])
        per_game[_team(r["team"])].append(
            {
                "week": int(_num(r.get("week"))),
                "opponent": _team(r["opponent_team"]),
                "rush_yards": _num(r.get("rushing_yards")),
                "pass_yards": _num(r.get("passing_yards")),
                "points": points,
                "opp_rush_yards_allowed": _num(opp.get("rushing_yards")),
                "opp_pass_yards_allowed": _num(opp.get("passing_yards")),
                "opp_points_allowed": opp_points,
                "sacks": _num(r.get("def_sacks")),
                "opp_dropbacks": _num(opp.get("attempts")) + _num(opp.get("sacks_suffered")),
            }
        )
    for games_list in per_game.values():
        games_list.sort(key=lambda x: x["week"])
    return dict(per_game)


def aggregate_tape(
    per_game: Mapping[str, list[dict[str, Any]]],
    last_n: int | None = None,
    roles: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Average each team's games (optionally only the last ``last_n``)."""
    teams: dict[str, dict[str, Any]] = {}
    for team, games in sorted(per_game.items()):
        window = games[-last_n:] if last_n else games
        if not window:
            continue
        row: dict[str, Any] = {
            k: v for k, v in (roles or {}).get(team, {}).items() if k in ROLE_FIELDS and v
        }
        for field in TAPE_NUMERIC_FIELDS:
            row[field] = round(sum(g[field] for g in window) / len(window), 1)
        row["games"] = len(window)
        row["weeks"] = [g["week"] for g in window]
        row["opponents"] = [g["opponent"] for g in window]
        teams[team] = row
    return teams


def load_existing_roles(path: Path) -> dict[str, dict[str, Any]]:
    """Role fields from an existing tape file; empty when absent or unreadable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    teams = raw.get("teams", raw) if isinstance(raw, dict) else {}
    if not isinstance(teams, dict):
        return {}
    return {
        _team(code): {k: row[k] for k in ROLE_FIELDS if row.get(k)}
        for code, row in teams.items()
        if isinstance(row, dict)
    }


def _name_key(name: Any) -> str:
    text = re.sub(r"[^a-z ]", "", str(name or "").lower().replace("-", " "))
    return " ".join(_SUFFIX_RE.sub("", text).split())


def slate_week(
    game_rows: Iterable[Mapping[str, str]], season: int, before: date | None
) -> int | None:
    """Week of the first regular-season game on/after ``before`` (None if unknown)."""
    weeks: list[int] = []
    for g in game_rows:
        if str(g.get("season")) != str(season) or g.get("game_type") != "REG":
            continue
        try:
            if before is not None and date.fromisoformat(str(g.get("gameday"))) < before:
                continue
            weeks.append(int(_num(g.get("week"))))
        except ValueError:
            continue
    return min(weeks) if weeks else None


def injury_report_status(
    injury_rows: Iterable[Mapping[str, str]],
    season: int | None,
    week: int | None,
    as_of_utc: datetime | None,
    run_mode: str | None = None,
) -> str:
    """Point-in-time status of the injury report for ``season``/``week`` (F02).

    ``no_cutoff`` without ``as_of_utc`` (offline/fixture builds). Otherwise a
    row revised after ``as_of_utc`` is ``revised_after_as_of``: nflverse keeps
    only each row's latest version, so the report as it stood cannot be rebuilt.
    Rows without a ``date_modified`` (the 2025/2026 files have no such column)
    are ``live_unstamped`` only when ``run_mode == "live"`` (the file is the
    current report); any other mode, including an unspecified one, fails closed
    as ``unstamped``. The decision uses the run mode, never how close as_of is
    to now.
    """
    if as_of_utc is None:
        return "no_cutoff"
    unstamped = False
    for r in injury_rows:  # naive stamps read as UTC, like depth-chart ``dt``
        if r.get("season_type", "REG") != "REG":
            continue
        if season is not None and r.get("season") and str(r.get("season")) != str(season):
            continue
        if week is not None and int(_num(r.get("week"))) != week:
            continue
        stamp = snapshot_time(r.get("date_modified"))
        if stamp is None:
            unstamped = True
        elif stamp > as_of_utc:
            return "revised_after_as_of"
    if unstamped:
        return "live_unstamped" if run_mode == "live" else "unstamped"
    return "point_in_time"


ADMISSIBLE_INJURY_STATUSES = ("point_in_time", "no_cutoff", "live_unstamped")


def inactive_players(
    injury_rows: Iterable[Mapping[str, str]],
    week: int | None,
    statuses: Iterable[str] = INACTIVE_STATUSES,
    season: int | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Players ruled ``statuses`` on the given week's report, per team.

    With ``week=None`` the latest reported week is used. With ``season`` rows
    stamped with another season are ignored (F02).
    """
    rows = [
        r for r in injury_rows
        if r.get("season_type", "REG") == "REG"
        and (season is None or not r.get("season") or str(r.get("season")) == str(season))
    ]
    if week is None:
        reported = [int(_num(r.get("week"))) for r in rows if r.get("week")]
        week = max(reported) if reported else None
    wanted = set(statuses)
    out: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        if week is None or int(_num(r.get("week"))) != week:
            continue
        if r.get("report_status") not in wanted:
            continue
        out[_team(r.get("team"))].append(
            {
                "name": str(r.get("full_name") or ""),
                "gsis_id": str(r.get("gsis_id") or ""),
                "status": str(r.get("report_status")),
                "position": str(r.get("position") or ""),
            }
        )
    return dict(out)


def inactive_roster_players(
    roster_rows: Iterable[Mapping[str, str]],
    week: int | None,
    season: int | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Players on Injured Reserve (RES), Practice Squad (DEV), Inactive (INA), PUP, or Cut.

    Once an NFL player is placed on Injured Reserve (``status == "RES"``) or the
    practice squad (``status == "DEV"``), teams drop them from the weekly practice
    injury report (``injuries_{season}.csv``). Reading each player's latest weekly
    roster entry at or before ``week`` catches every non-active roster status so
    IR/DEV/INA players never leak into depth-chart roles, usage signals, best bets,
    or alternate floor rankings.
    """
    rows = [
        r for r in roster_rows
        if r.get("game_type", "REG") in ("REG", "")
        and (season is None or not r.get("season") or str(r.get("season")) == str(season))
    ]
    if not rows:
        return {}
    if week is None:
        reported = [int(_num(r.get("week"))) for r in rows if r.get("week")]
        week = max(reported) if reported else None
    latest: dict[str, tuple[int, str, Mapping[str, str]]] = {}
    team_max_week: dict[str, int] = {}
    for r in rows:
        w = int(_num(r.get("week")))
        if week is not None and w > week:
            continue
        team = _team(r.get("team"))
        name = str(r.get("full_name") or r.get("player_name") or "").strip()
        if not team or not name:
            continue
        if w > team_max_week.get(team, -1):
            team_max_week[team] = w
        pid = str(r.get("gsis_id") or "").strip() or _name_key(name)
        prev = latest.get(pid)
        if prev is None or w >= prev[0]:
            latest[pid] = (w, team, r)

    out: dict[str, list[dict[str, str]]] = defaultdict(list)
    for _pid, (w, team, r) in latest.items():
        if w < team_max_week.get(team, w):
            continue
        st = str(r.get("status") or "").strip().upper()
        if not st or st in ACTIVE_ROSTER_STATUSES:
            continue
        out[team].append(
            {
                "name": str(r.get("full_name") or r.get("player_name") or ""),
                "gsis_id": str(r.get("gsis_id") or ""),
                "status": st,
                "position": str(r.get("position") or ""),
            }
        )
    return dict(out)


def merge_inactives(
    *sources: Mapping[str, list[dict[str, str]]] | None,
) -> dict[str, list[dict[str, str]]]:
    """Deduplicate inactive player dicts per team by gsis_id and normalized name key."""
    merged: dict[str, list[dict[str, str]]] = defaultdict(list)
    seen_ids: dict[str, set[str]] = defaultdict(set)
    seen_names: dict[str, set[str]] = defaultdict(set)
    for src in sources:
        if not src:
            continue
        for raw_team, players in src.items():
            team = _team(raw_team)
            for p in players:
                name = str(p.get("name") or "").strip()
                if not name:
                    continue
                gsis = str(p.get("gsis_id") or "").strip()
                nkey = _name_key(name)
                if (gsis and gsis in seen_ids[team]) or (nkey and nkey in seen_names[team]):
                    continue
                if gsis:
                    seen_ids[team].add(gsis)
                if nkey:
                    seen_names[team].add(nkey)
                merged[team].append(dict(p))
    return dict(merged)


_EASTERN = ZoneInfo("America/New_York")


def snapshot_time(dt: Any) -> datetime | None:
    """Aware UTC time of a depth-chart ``dt`` stamp.

    A date-only stamp reads as 00:00 Eastern that day; a naive timestamp is UTC.
    """
    text = str(dt or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10:
            return datetime.combine(date.fromisoformat(text), time(0), _EASTERN).astimezone(UTC)
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(UTC)


def _after_as_of(dt: str, as_of: date | datetime | None) -> bool:
    """True when snapshot ``dt`` is not knowable at ``as_of``.

    An aware ``datetime`` compares full timestamps (a 23:00 snapshot is after a
    10:00 run on the same day); a plain ``date`` keeps the whole day.
    """
    if as_of is None:
        return False
    if isinstance(as_of, datetime):
        stamp = snapshot_time(dt)
        return stamp is None or stamp > as_of
    return dt[:10] > as_of.isoformat()


def _as_of_day(as_of: date | datetime) -> date:
    return as_of.astimezone(_EASTERN).date() if isinstance(as_of, datetime) else as_of


ROLE_POSITIONS = frozenset({"QB", "RB", "TE", "WR"})
# Oldest a tape (or a depth snapshot inside one) may be relative to the slate (F02/F18).
TAPE_MAX_AGE_DAYS = 7


def _stale(dt: str, as_of: date | datetime | None) -> bool:
    """True when snapshot ``dt`` is more than TAPE_MAX_AGE_DAYS before ``as_of``."""
    if as_of is None:
        return False
    day = as_of.date() if isinstance(as_of, datetime) else as_of
    try:
        snap = date.fromisoformat(dt[:10])
    except ValueError:
        return True
    return (day - snap).days > TAPE_MAX_AGE_DAYS


def depth_chart_roles(
    depth_rows: Iterable[Mapping[str, str]],
    inactive: Mapping[str, list[dict[str, str]]] | None = None,
    as_of: date | datetime | None = None,
) -> dict[str, dict[str, str]]:
    """Top healthy QB/RB/TE plus outside and slot WR per team.

    Each role position (QB, RB, TE, WR) is read from the team's newest snapshot
    that lists that position: nflverse sometimes posts a partial snapshot (e.g.
    defense only), which must not blank the offense from the previous full one.
    ``as_of`` keeps only snapshots knowable then: an aware datetime is compared to
    the full snapshot timestamp, a date keeps snapshots dated on or before that day.
    A snapshot more than ``TAPE_MAX_AGE_DAYS`` before ``as_of`` is stale and never
    used, so a weeks-old chart cannot name a probable starter.
    """
    latest: dict[tuple[str, str], str] = {}
    by_pos: dict[tuple[str, str], list[Mapping[str, str]]] = defaultdict(list)
    for r in depth_rows:
        dt = str(r.get("dt") or "")
        pos = str(r.get("pos_abb") or "")
        if not dt or pos not in ROLE_POSITIONS or _after_as_of(dt, as_of) or _stale(dt, as_of):
            continue
        key = (_team(r.get("team")), pos)
        if dt > latest.get(key, ""):
            latest[key] = dt
            by_pos[key] = []
        if dt == latest[key]:
            by_pos[key].append(r)
    by_team: dict[str, list[Mapping[str, str]]] = defaultdict(list)
    for (team, _pos), pos_rows in by_pos.items():
        by_team[team].extend(pos_rows)

    roles: dict[str, dict[str, str]] = {}
    for team, rows in by_team.items():
        out_ids = {p["gsis_id"] for p in (inactive or {}).get(team, []) if p.get("gsis_id")}
        out_names = {_name_key(p["name"]) for p in (inactive or {}).get(team, [])}

        def healthy(r: Mapping[str, str]) -> bool:
            gsis = str(r.get("gsis_id") or "")
            if gsis and gsis in out_ids:
                return False
            return _name_key(r.get("player_name")) not in out_names

        def best(pos: str, slots: set[str] | None = None, skip: str = "") -> str | None:
            cands = [
                r
                for r in rows
                if r.get("pos_abb") == pos
                and (slots is None or str(r.get("pos_slot")) in slots)
                and healthy(r)
                and r.get("player_name") != skip
            ]
            cands.sort(key=lambda r: _num(r.get("pos_rank")) or 99.0)
            return str(cands[0]["player_name"]) if cands else None

        team_roles: dict[str, str] = {}
        for role, pos in (("qb", "QB"), ("rb1", "RB"), ("te", "TE")):
            name = best(pos)
            if name:
                team_roles[role] = name
        deep = best("WR", OUTSIDE_WR_SLOTS) or best("WR")
        if deep:
            team_roles["wr_deep"] = deep
        slot = best("WR", SLOT_WR_SLOTS, skip=deep or "") or best("WR", skip=deep or "")
        if slot:
            team_roles["wr_slot"] = slot
        roles[team] = team_roles
    return roles


def defensive_starters_out(
    depth_rows: Iterable[Mapping[str, str]],
    inactive: Mapping[str, list[dict[str, str]]],
    as_of: date | datetime | None = None,
) -> dict[str, list[str]]:
    """Inactive players who held a rank-1 defensive spot on a recent depth chart.

    Snapshots after ``as_of`` or more than ``DEF_STARTER_LOOKBACK_DAYS`` before it
    are ignored. Players are matched by gsis id, then by name.
    """
    earliest = (
        (_as_of_day(as_of) - timedelta(days=DEF_STARTER_LOOKBACK_DAYS)).isoformat() if as_of else ""
    )
    starter_ids: dict[str, set[str]] = defaultdict(set)
    starter_names: dict[str, set[str]] = defaultdict(set)
    for r in depth_rows:
        dt = str(r.get("dt") or "")
        day = dt[:10]
        if not day or day < earliest or _after_as_of(dt, as_of):
            continue
        if not str(r.get("pos_grp") or "").endswith(DEFENSIVE_POS_GRP_SUFFIX):
            continue
        if _num(r.get("pos_rank")) != 1:
            continue
        team = _team(r.get("team"))
        if r.get("gsis_id"):
            starter_ids[team].add(str(r["gsis_id"]))
        starter_names[team].add(_name_key(r.get("player_name")))

    out: dict[str, list[str]] = {}
    for raw_team, players in inactive.items():
        team = _team(raw_team)
        names = [
            p["name"]
            for p in players
            if (p.get("gsis_id") and p["gsis_id"] in starter_ids[team])
            or _name_key(p["name"]) in starter_names[team]
        ]
        if names:
            out[team] = sorted(names)
    return out


def _clamp_grade(value: float) -> float:
    return round(max(20.0, min(99.0, value)), 1)


def _zscores(values: Mapping[str, float]) -> dict[str, float]:
    if len(values) < 2:
        return {k: 0.0 for k in values}
    mean = sum(values.values()) / len(values)
    var = sum((v - mean) ** 2 for v in values.values()) / len(values)
    sd = var**0.5 or 1.0
    return {k: (v - mean) / sd for k, v in values.items()}


def team_pressures(pfr_def_rows: Iterable[Mapping[str, str]]) -> dict[tuple[str, int], float]:
    """Sum PFR ``def_pressures`` per (team, week) for regular-season games."""
    totals: dict[tuple[str, int], float] = defaultdict(float)
    for r in pfr_def_rows:
        if r.get("game_type", "REG") != "REG":
            continue
        totals[(_team(r.get("team")), int(_num(r.get("week"))))] += _num(r.get("def_pressures"))
    return dict(totals)


def pass_rush_grades(
    per_game: Mapping[str, list[dict[str, Any]]],
    pressures: Mapping[tuple[str, int], float],
    last_n: int | None = None,
) -> dict[str, dict[str, float]]:
    """League-relative pass-rush grade from pressures per opponent dropback.

    Only games with both a pressure total and opponent dropbacks count.
    """
    rates: dict[str, float] = {}
    for team, games in per_game.items():
        window = games[-last_n:] if last_n else games
        num = den = 0.0
        for g in window:
            key = (team, g["week"])
            if key in pressures and g.get("opp_dropbacks"):
                num += pressures[key]
                den += g["opp_dropbacks"]
        if den > 0:
            rates[team] = num / den
    z = _zscores(rates)
    return {
        t: {
            "pressure_rate": round(rates[t], 3),
            "pass_rush": _clamp_grade(PASS_RUSH_BASE + PASS_RUSH_PER_SD * z[t]),
        }
        for t in rates
    }


def qb_grades(
    qbr_rows: Iterable[Mapping[str, str]],
    starters: Mapping[str, str],
    season: int,
    before_week: int | None = None,
) -> dict[str, dict[str, float]]:
    """League-relative grade for each team's listed starter from play-weighted QBR.

    QBR is pooled per QB across teams for regular-season weeks before
    ``before_week``; QBs under ``MIN_QB_PLAYS`` plays are left ungraded.
    """
    plays: dict[str, float] = defaultdict(float)
    weighted: dict[str, float] = defaultdict(float)
    for r in qbr_rows:
        if str(r.get("season")) != str(season) or r.get("season_type") != "Regular":
            continue
        week = int(_num(r.get("week_num") or r.get("game_week")))
        if before_week is not None and week >= before_week:
            continue
        n = _num(r.get("qb_plays"))
        key = _name_key(r.get("name_display"))
        plays[key] += n
        weighted[key] += n * _num(r.get("qbr_total"))
    qbr = {k: weighted[k] / plays[k] for k in plays if plays[k] >= MIN_QB_PLAYS}
    z = _zscores(qbr)
    out: dict[str, dict[str, float]] = {}
    for team, name in starters.items():
        key = _name_key(name)
        if key in qbr:
            out[team] = {
                "qbr": round(qbr[key], 1),
                "qb_grade": _clamp_grade(QB_GRADE_BASE + QB_GRADE_PER_SD * z[key]),
            }
    return out


def _advanced_grades(
    season: int,
    before: date | None,
    game_rows: list[dict[str, str]],
    per_game: Mapping[str, list[dict[str, Any]]],
    starters: Mapping[str, str],
    last_n: int | None,
) -> dict[str, dict[str, float]]:
    """Pass-rush and QB grades merged per team; empty parts on fetch failure."""
    grades: dict[str, dict[str, float]] = defaultdict(dict)
    try:
        pressures = team_pressures(fetch_csv(PFR_DEF_URL.format(season=season)))
        for team, vals in pass_rush_grades(per_game, pressures, last_n).items():
            grades[team].update(vals)
    except Exception as exc:  # grades are optional; engine falls back to sacks
        logger.warning("Pressure grades unavailable: %s", exc)
    try:
        week = slate_week(game_rows, season, before) if before else None
        for team, vals in qb_grades(fetch_csv(QBR_URL), starters, season, week).items():
            grades[team].update(vals)
    except Exception as exc:  # engine falls back to the pass-yards proxy
        logger.warning("QBR grades unavailable: %s", exc)
    return dict(grades)


def _filter_chronic_defensive_inactives(
    weekly_injuries: Mapping[str, list[dict[str, str]]],
    injury_rows: Iterable[Mapping[str, str]],
    week: int | None,
    season: int | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Exclude defenders already Out/Doubtful in both week-1 and week-2.

    A defender who has already missed two or more consecutive prior weeks is
    already reflected in the team's recent defensive tape and market total, so
    counting him again in ``defensive_starters_out`` double-counts his absence.
    """
    if week is None or week <= 2:
        return {t: list(ps) for t, ps in weekly_injuries.items()}
    prev1 = inactive_players(injury_rows, week - 1, season=season)
    prev2 = inactive_players(injury_rows, week - 2, season=season)
    filtered: dict[str, list[dict[str, str]]] = {}
    for team, players in weekly_injuries.items():
        p1_keys = {_name_key(p["name"]) for p in prev1.get(team, [])}
        p2_keys = {_name_key(p["name"]) for p in prev2.get(team, [])}
        chronic = p1_keys & p2_keys
        kept = [p for p in players if _name_key(p["name"]) not in chronic]
        if kept:
            filtered[team] = kept
    return filtered


def _auto_roles(
    season: int,
    before: date | None,
    game_rows: list[dict[str, str]],
    as_of_utc: datetime | None = None,
    run_mode: str | None = None,
) -> tuple[
    dict[str, dict[str, str]], dict[str, list[dict[str, str]]] | None, dict[str, list[str]],
    str | None, dict[str, list[dict[str, str]]] | None,
]:
    """Depth-chart roles, inactives, defensive starters out, injury status, and questionables.

    Inactives are None when the injury report could not be fetched, so callers
    never mistake a failed fetch for a report with nobody out. When the injury
    report is admitted, non-active weekly roster entries (``RES`` Injured Reserve,
    ``DEV`` Practice Squad, ``INA`` Inactive, ``PUP``, ``CUT``) up to ``week``
    are merged into ``injuries`` so players removed from the 53-man active roster
    cannot leak into roles, usage signals, best bets, or alternate floors.
    ``defensive_starters_out`` uses only the weekly injury report excluding
    defenders already Out/Doubtful for 2+ prior weeks so season-long IR/practice-squad
    entries do not inflate ``DIDF_SCORE_BOOST``.
    """
    status: str | None = None
    week = slate_week(game_rows, season, before)
    def_injuries: dict[str, list[dict[str, str]]] = {}
    questionable: dict[str, list[dict[str, str]]] | None = None
    try:
        injury_rows = fetch_csv(INJURIES_URL.format(season=season))
        injuries: dict[str, list[dict[str, str]]] | None = inactive_players(
            injury_rows, week, season=season
        )
        questionable = inactive_players(
            injury_rows, week, statuses=("Questionable",), season=season
        )
        status = injury_report_status(injury_rows, season, week, as_of_utc, run_mode)
        if status not in ADMISSIBLE_INJURY_STATUSES:
            # Not the report as it stood at as_of: treat as not loaded (F02).
            logger.warning("Injury report not point-in-time (%s); not used", status)
            injuries = None
            questionable = None
        elif injuries is not None:
            def_injuries = _filter_chronic_defensive_inactives(
                injuries, injury_rows, week, season=season
            )
    except Exception as exc:  # the trace reports the injury pillar as MISSING
        logger.warning("Injury report unavailable: %s", exc)
        injuries = None
        questionable = None
    if injuries is not None:
        try:
            roster_rows = fetch_csv(WEEKLY_ROSTER_URL.format(season=season))
            roster_inactive = inactive_roster_players(roster_rows, week, season=season)
            injuries = merge_inactives(injuries, roster_inactive)
        except Exception as exc:
            logger.warning("Weekly roster status unavailable, keeping injury report only: %s", exc)
    try:
        depth_rows = fetch_csv(DEPTH_CHART_URL.format(season=season))
        cutoff: date | datetime | None = as_of_utc or before
        roles = depth_chart_roles(depth_rows, injuries or {}, as_of=cutoff)
        defensive_out = defensive_starters_out(depth_rows, def_injuries, as_of=cutoff)
    except Exception as exc:  # roles are an enhancement; keep the tape build alive
        logger.warning("Auto roles unavailable, keeping existing roles: %s", exc)
        roles, defensive_out = {}, {}
    return roles, injuries, defensive_out, status, questionable


def build_tape_payload(
    season: int,
    before: date | None = None,
    last_n: int | None = None,
    roles: Mapping[str, Mapping[str, Any]] | None = None,
    team_rows: list[dict[str, str]] | None = None,
    game_rows: list[dict[str, str]] | None = None,
    auto_roles: bool = True,
    depth_roles: Mapping[str, Mapping[str, str]] | None = None,
    inactive: Mapping[str, list[dict[str, str]]] | None = None,
    advanced: bool = True,
    grades: Mapping[str, Mapping[str, float]] | None = None,
    defensive_out: Mapping[str, list[str]] | None = None,
    as_of_utc: datetime | None = None,
    run_mode: str | None = None,
    questionable: Mapping[str, list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """Fetch (unless rows are supplied) and assemble the tape JSON payload.

    With ``auto_roles`` the depth chart + injury report are fetched unless
    ``depth_roles``/``inactive`` are supplied; depth-chart roles override
    ``roles`` field by field, and the same fetch supplies ``defensive_out``.
    With ``advanced`` the pass-rush and QB grades are fetched unless
    ``grades`` is supplied. ``as_of_utc`` (aware) is the point in time the tape
    claims to represent; depth snapshots after it are ignored and it is recorded
    in the envelope.
    """
    if team_rows is None:
        team_rows = fetch_csv(TEAM_WEEK_URL.format(season=season))
    if game_rows is None:
        game_rows = fetch_csv(SCHEDULES_URL)
    injury_status: str | None = None
    if auto_roles and depth_roles is None and inactive is None:
        depth_roles, inactive, defensive_out, injury_status, questionable = _auto_roles(
            season, before, game_rows, as_of_utc, run_mode
        )
    # Only an injury report that was actually fetched (or supplied) counts as loaded.
    injury_report_loaded = inactive is not None
    merged: dict[str, dict[str, Any]] = {t: dict(r) for t, r in (roles or {}).items()}
    for team, team_roles in (depth_roles or {}).items():
        merged.setdefault(team, {}).update(team_roles)
    per_game = build_per_game(team_rows, game_rows, season, before)
    teams = aggregate_tape(per_game, last_n=last_n, roles=merged)
    if advanced and grades is None:
        starters = {t: str(r["qb"]) for t, r in teams.items() if r.get("qb")}
        grades = _advanced_grades(season, before, game_rows, per_game, starters, last_n)
    for team, vals in (grades or {}).items():
        if team in teams:
            teams[team].update(vals)
    weeks = sorted({w for row in teams.values() for w in row["weeks"]})
    return {
        "season": season,
        "week": f"{weeks[0]}-{weeks[-1]}" if weeks else None,
        "before": before.isoformat() if before else None,
        "as_of_utc": as_of_utc.astimezone(UTC).isoformat() if as_of_utc else None,
        "last_n": last_n,
        "source": (
            "nflverse-data stats_team_week + schedules; per-game averages; "
            "pass_yards = gross passing"
        ),
        "roles_source": "nflverse depth_charts + injuries" if depth_roles else "existing tape",
        "grades_source": "pfr_advstats pressures + espn qbr" if grades else None,
        "inactive": {t: sorted(p["name"] for p in ps) for t, ps in sorted((inactive or {}).items())},
        "questionable": {
            t: sorted(p["name"] for p in ps) for t, ps in sorted((questionable or {}).items())
        },
        "injury_report_loaded": injury_report_loaded,
        "injury_report_status": injury_status,
        "run_mode": run_mode,
        "defensive_starters_out": {
            t: list(names) for t, names in sorted((defensive_out or {}).items())
        },
        "teams": teams,
    }


def tape_team_lists(raw: Any, key: str) -> dict[str, list[str]]:
    """``{team: [names]}`` block ``key`` of a parsed tape payload (empty when absent)."""
    block = raw.get(key) if isinstance(raw, dict) else None
    if not isinstance(block, dict):
        return {}
    return {_team(t): [str(n) for n in names] for t, names in block.items() if isinstance(names, list)}


def _load_tape_team_lists(nfl_dir: Path | str, key: str) -> dict[str, list[str]]:
    """``{team: [names]}`` block ``key`` of ``<nfl_dir>/tape/prior_week.json`` (empty when absent)."""
    try:
        raw = json.loads((Path(nfl_dir) / "tape" / "prior_week.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return tape_team_lists(raw, key)


def load_tape_inactives(nfl_dir: Path | str) -> dict[str, list[str]]:
    """``inactive`` block of ``<nfl_dir>/tape/prior_week.json`` (empty when absent)."""
    return _load_tape_team_lists(nfl_dir, "inactive")


def load_tape_defensive_out(nfl_dir: Path | str) -> dict[str, list[str]]:
    """``defensive_starters_out`` block of the tape (empty for tapes written before it existed)."""
    return _load_tape_team_lists(nfl_dir, "defensive_starters_out")


def write_tape(path: Path, payload: Mapping[str, Any]) -> Path | None:
    """Atomically write ``payload``; keep the previous file as ``<name>.prev.json``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    with file_lock(path):  # backup + replace as one step per writer (F27)
        if path.exists():
            backup = path.with_name(path.stem + ".prev" + path.suffix)
            atomic_write_bytes(backup, path.read_bytes())
        atomic_write_text(path, json.dumps(payload, indent=2))  # unique temp name (F27)
    return backup


def refresh_prior_week_tape(
    nfl_dir: Path,
    season: int,
    before: date | None = None,
    last_n: int | None = None,
    as_of_utc: datetime | None = None,
    run_mode: str | None = None,
    path: Path | None = None,
) -> Path:
    """Rebuild ``<nfl_dir>/tape/prior_week.json`` (or ``path``) and return its path.

    ``path`` lets a non-live run build its own tape instead of rewriting the
    shared one that live runs read (F27).

    The envelope records ``as_of_utc`` (the point in time the tape represents)
    and ``fetched_at_utc`` so a run can check the tape was knowable at its cutoff.
    """
    path = Path(path) if path is not None else Path(nfl_dir) / "tape" / "prior_week.json"
    payload = build_tape_payload(
        season, before=before, last_n=last_n, roles=load_existing_roles(path), as_of_utc=as_of_utc,
        run_mode=run_mode,
    )
    payload["fetched_at_utc"] = datetime.now(UTC).isoformat()
    if not payload["teams"]:
        raise ValueError(f"nflverse returned no completed {season} games before {before}")
    write_tape(path, payload)
    logger.info(
        "Refreshed matchup tape %s: %d teams, weeks %s",
        path,
        len(payload["teams"]),
        payload["week"],
    )
    return path
