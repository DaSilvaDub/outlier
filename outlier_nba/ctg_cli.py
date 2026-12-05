"""CLI handlers for Cleaning the Glass: ``ctg-import`` and the ``backtest --ctg-store`` join.

Kept out of ``cli.py`` so that file stays focused on the pipeline commands. Nothing here touches
the network or writes inside the repository: the CTG store is a local cache outside git, and the
NBA Drive hub is never opened (``ctg-sync`` owns that).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from outlier_nba.ingest import ctg
from outlier_nba.ingest.ctg_reconcile import reconcile
from outlier_nba.ingest.espn import GameRow
from outlier_nba.run_context import nba_season_for_date

EXIT_OK = 0
EXIT_REFUSED = 2  # unreadable input, missing store, or a store location we will not write
EXIT_PARSE = 4  # a CTG file that does not have the documented shape
EXIT_COVERAGE = 6  # same code as the SBRO coverage gate

_REPO_ROOT = Path(__file__).resolve().parents[1]
_ET = ZoneInfo("America/New_York")


def _emit(**fields: Any) -> None:
    print(json.dumps(fields, sort_keys=True, default=str))


def _store_inside_repo(store: Path) -> bool:
    return store.resolve().is_relative_to(_REPO_ROOT)


def _parse_as_of(text: str | None, path: Path) -> datetime:
    """``--as-of`` if given, else the file's mtime in UTC. Must be timezone-aware."""
    if text is None:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC)
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise ctg.CTGParseError(f"--as-of is not an ISO timestamp: {text!r}") from exc


def _import_one(conn: sqlite3.Connection, path: Path, args: argparse.Namespace) -> None:
    as_of = _parse_as_of(args.as_of, path)
    raw = path.read_bytes()
    if args.team:
        team = ctg.resolve_ctg_team(args.team)
        if team is None:
            raise ctg.CTGParseError(f"unresolved team {args.team!r}")
        games = ctg.parse_gamelog(raw, team=team, name=path.name, season=args.season)
        result = ctg.import_gamelog(
            conn, games, file_sha256=hashlib.sha256(raw).hexdigest(), as_of_utc=as_of
        )
        kind = "gamelog"
    else:
        table = ctg.read_season_table(path)
        result = ctg.import_season_table(conn, table, season=args.season, as_of_utc=as_of)
        kind = table.name
    status = "imported" if result.inserted else "already_imported"
    _emit(file=path.name, kind=kind, status=status, as_of=as_of.astimezone(UTC).isoformat())


def run_ctg_import(args: argparse.Namespace) -> int:
    """Import hand-downloaded CTG files into the local store. Exit 4 on a malformed file."""
    store = args.store or ctg.default_store()
    if _store_inside_repo(store):
        _emit(error=f"store {store} is inside the repository; the CTG store lives outside git")
        return EXIT_REFUSED
    args.season = args.season or nba_season_for_date(datetime.now(_ET).date().isoformat())
    store.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(store, timeout=30)
    try:
        ctg.ensure_schema(conn)
        for path in args.files:
            try:
                _import_one(conn, path, args)
            except ctg.CTGParseError as exc:
                _emit(file=path.name, status="error", error=str(exc))
                return EXIT_PARSE
            except OSError as exc:
                _emit(file=path.name, status="error", error=f"unreadable: {exc}")
                return EXIT_REFUSED
    finally:
        conn.close()
    return EXIT_OK


def _matched_by_season(
    alt_eff: Mapping[str, tuple[float, float]], games: Sequence[GameRow]
) -> dict[str, int]:
    season_of = {g.game_id: g.season for g in games}
    out: dict[str, int] = {}
    for game_id in alt_eff:
        season = season_of[game_id]
        out[season] = out.get(season, 0) + 1
    return dict(sorted(out.items()))


def alt_eff_from_store(
    store: Path,
    games: Sequence[GameRow],
    scored_seasons: Sequence[str],
    *,
    min_season_games: int,
    allow_partial: bool,
) -> tuple[dict[str, tuple[float, float]] | None, dict[str, Any], int | None]:
    """Reconcile the CTG store to ``games``: ``(alt_eff, join_report, exit_code_or_None)``.

    Fails with exit 6 when a scored season has fewer than ``min_season_games`` matched games
    (unless ``allow_partial``), and always when nothing matched at all: a run that asked for
    the CTG target must not quietly fall back to the ESPN one.
    """
    if not store.exists():
        _emit(error=f"CTG store not found: {store} (run ctg-sync or ctg-import first)")
        return None, {}, EXIT_REFUSED
    conn = sqlite3.connect(store, timeout=30)
    try:
        ctg.ensure_schema(conn)
        logs = ctg.load_team_games(conn)
    finally:
        conn.close()
    result = reconcile(logs, games)
    matched = _matched_by_season(result.alt_eff, games)
    problems = [
        f"{season}: {matched.get(season, 0)} matched CTG games (< {min_season_games})"
        for season in scored_seasons
        if matched.get(season, 0) < min_season_games
    ]
    report: dict[str, Any] = {
        "counts": dict(result.counts),
        "flagged_teams": sorted(result.flagged_teams),
        "team_match_share": {t: round(s, 4) for t, s in sorted(result.team_share.items())},
        "matched_by_season": matched,
        "coverage_problems": problems,
    }
    _emit(ctg_join=report)
    if not result.alt_eff or (problems and not allow_partial):
        _emit(ctg_coverage_unavailable="; ".join(problems) or "no CTG game matched an ESPN game")
        return None, report, EXIT_COVERAGE
    return result.alt_eff, report, None
