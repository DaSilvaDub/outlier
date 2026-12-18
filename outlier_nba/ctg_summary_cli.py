"""CLI handlers for the CTG Game Summary emails: ``ctg-summary-sync`` and ``ctg-summary-closing``.

Network-free. The NBA Drive hub is only read; the store is a local cache outside git and outside
the hub. See ``outlier_nba.ingest.ctg_summary`` and ``docs/nba/ctg-game-summary.md``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from outlier_nba import data_dirs
from outlier_nba.ingest import ctg_hub, ctg_summary, espn

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_NO_HUB = 5
EXIT_COVERAGE = 6
STALE_HOURS = 72  # in-season, a gap this long means the script or the subscription stopped

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _emit(**fields: Any) -> None:
    print(json.dumps(fields, sort_keys=True, default=str, indent=1))


def _bad_store(store: Path, root: Path | None = None) -> str | None:
    resolved = store.resolve()
    if resolved.is_relative_to(_REPO_ROOT):
        return f"store {store} is inside the repository; use a local cache outside git"
    if root is not None and resolved.is_relative_to(root.resolve()):
        return f"store {store} is inside NBA_ROOT; the hub is read-only"
    return None


def run_summary_sync(args: argparse.Namespace) -> int:
    """Copy saved CTG Game Summary emails from the hub into the local store."""
    root = args.nba_root or ctg_hub.nba_root()
    if not root.is_dir():
        _emit(error=f"NBA_ROOT not found: {root} (is the Drive mounted?)")
        return EXIT_NO_HUB
    store = args.store or ctg_summary.default_summary_store()
    if problem := _bad_store(store, root):
        _emit(error=problem)
        return EXIT_REFUSED
    folder = root / ctg_summary.SUMMARY_DIR
    if not folder.is_dir():
        _emit(error=f"{folder} not found: run the Apps Script (docs/nba/ctg-game-summary.md)")
        return EXIT_NO_HUB
    store.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(store, timeout=30)
    try:
        report = ctg_summary.sync_from_hub(conn, root)
    finally:
        conn.close()
    age = ctg_summary.newest_age(report)
    stale = age is not None and age.total_seconds() > STALE_HOURS * 3600
    _emit(
        store=str(store),
        counts=dict(report.counts),
        newest_received_utc=report.newest_received_utc,
        newest_age_hours=None if age is None else round(age.total_seconds() / 3600, 1),
        stale_warning=(
            f"newest email is over {STALE_HOURS}h old: check the Apps Script trigger and the "
            "CTG subscription (offseason gaps are expected)" if stale else None
        ),
        rejected=report.rejected,
        unparsed_lines=report.unparsed,
        suspect_games=report.suspect,
    )  # fmt: skip
    return EXIT_OK  # rejections and suspect rows are data-quality findings, not failures


def _protected_output(out: Path) -> str | None:
    resolved = out.resolve()
    for name in ("calibration", "data"):
        if resolved.is_relative_to(_REPO_ROOT / name):
            return f"refusing to write inside {name}/ (agents never write there): {out}"
    return None


def run_summary_minutes(args: argparse.Namespace) -> int:
    """Tag settled NBA props with CTG minutes flags (read-only on the ledger)."""
    from outlier_nba.track import minutes_tags
    from outlier_scrapers import paths

    store = args.store or ctg_summary.default_summary_store()
    ledger = args.ledger or paths.FEEDBACK_DB_PATH
    for label, path in (("summary store", store), ("feedback ledger", ledger)):
        if not Path(path).exists():
            _emit(error=f"{label} not found: {path}")
            return EXIT_REFUSED
    if args.out and (problem := _protected_output(args.out)):
        _emit(error=problem)
        return EXIT_REFUSED
    since = datetime.fromisoformat(args.since).date() if args.since else None
    props = minutes_tags.read_settled_props(Path(ledger), since)
    conn = sqlite3.connect(store, timeout=30)
    try:
        ctg_summary.ensure_summary_schema(conn)
        tagged = minutes_tags.tag_props(props, conn)
    finally:
        conn.close()
    result = minutes_tags.report(tagged)
    if args.out:
        args.out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
        _emit(out=str(args.out), settled_props=result["settled_props"])
    else:
        _emit(**result)
    return EXIT_OK


def run_summary_blowout(args: argparse.Namespace) -> int:
    """Walk-forward test of blowout risk against the spread (report only; nothing is wired)."""
    from outlier_nba.track import blowout_calibration

    store = args.store or ctg_summary.default_summary_store()
    if not Path(store).exists():
        _emit(error=f"summary store not found: {store} (run ctg-summary-sync first)")
        return EXIT_REFUSED
    if args.out and (problem := _protected_output(args.out)):
        _emit(error=problem)
        return EXIT_REFUSED
    conn = sqlite3.connect(store, timeout=30)
    try:
        ctg_summary.ensure_summary_schema(conn)
        games = ctg_summary.games_asof(conn, datetime.now(UTC))
    finally:
        conn.close()
    if args.null_audit:
        result = blowout_calibration.null_audit(games)
    else:
        result = blowout_calibration.report(games, null_as_zero=not args.drop_null_garbage)
    if args.out:
        args.out.write_text(json.dumps(result, indent=1), encoding="utf-8")
        _emit(out=str(args.out), verdict=result.get("gate", {}).get("verdict"))
    else:
        _emit(**result)
    return EXIT_OK


def run_summary_closing(args: argparse.Namespace) -> int:
    """Join stored summaries to ESPN games and write the spread CSV."""
    store = args.store or ctg_summary.default_summary_store()
    if not store.exists():
        _emit(error=f"summary store not found: {store} (run ctg-summary-sync first)")
        return EXIT_REFUSED
    try:
        espn_store = args.espn_store or data_dirs.store_path()
    except data_dirs.NonDurableLocationError as exc:
        _emit(error=f"refused: {exc}")
        return EXIT_REFUSED
    if not Path(espn_store).exists():
        _emit(error=f"ESPN games store not found: {espn_store}")
        return EXIT_REFUSED
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else datetime.now(UTC)
    if as_of.tzinfo is None:
        _emit(error="--as-of must be a timezone-aware ISO timestamp")
        return EXIT_REFUSED
    conn = sqlite3.connect(store, timeout=30)
    try:
        ctg_summary.ensure_summary_schema(conn)
        stored = ctg_summary.games_asof(conn, as_of)
    finally:
        conn.close()
    result = ctg_summary.match_to_espn(stored, espn.load_games(Path(espn_store)))
    written = ctg_summary.write_spread_csv(args.out, result.matched)
    _emit(
        out=str(args.out),
        as_of=as_of,
        rows_written=written,
        counts=result.counts,
        espn_games_on_emailed_days_without_email_row=result.espn_not_in_email,
        suspect_rows_withheld=sum(1 for m in result.matched if m.suspect),
        note="spread only: CTG gives no moneyline/total, so closing.lines_from_csv ignores these",
    )
    if written == 0:
        _emit(error="no spread rows written (no email matched an ESPN game)")
        return EXIT_COVERAGE
    return EXIT_OK
