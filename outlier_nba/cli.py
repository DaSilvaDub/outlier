"""NBA CLI (Phase 1 shadow capture and settlement; Phase 2 team model).

    python -m outlier_nba.cli capture [--db LEDGER] [--nba-dir DIR] [--fixture]
    python -m outlier_nba.cli settle  [--db LEDGER] [--lookback-days N]
    python -m outlier_nba.cli backfill --stage scoreboard|summary|build [--seasons A:B]
    python -m outlier_nba.cli ratings [--date D] [--no-refresh]   # refresh results, fit as of D
    python -m outlier_nba.cli run     [--date D] [--nba-dir DIR]  # price the slate, SHADOW only
    python -m outlier_nba.cli slate   [--date D] [--draws N]      # 9-part report with Outlier-first odds
    python -m outlier_nba.cli backtest [--seasons A:B] [--tune-season S]

Exit codes: 0 OK, 1 auth/IO failure, 3 a required stage did not pass (publication
withheld; the bundle is kept). No reasoning-model calls anywhere in this CLI.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from outlier_nba import data_dirs
from outlier_nba.ingest import outlier as ingest
from outlier_nba.pipeline import EXIT_OK, NbaPipeline, PipelineResult, Stage
from outlier_nba.receipts import StageReceipt, failing, receipt
from outlier_nba.run_context import AsOfReader, RunContext, make_run_context
from outlier_nba.run_writer import RunWriter
from outlier_nba.track import capture as capture_mod
from outlier_scrapers import paths

logger = structlog.get_logger("outlier_nba.cli")

DEFAULT_NBA_DIR = paths.PROJECT_ROOT / "data" / "NBA"
DEFAULT_STORE_PATH = DEFAULT_NBA_DIR / "store" / "nba_games.sqlite3"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _slate_date(slate: ingest.Slate, as_of: datetime) -> str:
    """Eastern date of the first open tip (NBA slates are named by US evening date)."""
    from zoneinfo import ZoneInfo

    tips = sorted(r.tip for r in slate.records) or [as_of]
    return tips[0].astimezone(ZoneInfo("America/New_York")).date().isoformat()


def run_capture(
    client: ingest.NbaClient,
    *,
    db_path: Path,
    nba_dir: Path,
    published_dir: Path | None = None,
    clock: Callable[[], datetime] = _utc_now,
    fixture: bool = False,
    method: str = "shin",
) -> PipelineResult:
    """Fetch the live NBA slate and record it as SHADOW rows, gated by stage receipts."""
    bundle = ingest.fetch_raw(client, clock=clock)
    as_of = bundle.fetch_finished
    slate = ingest.normalize_slate(bundle, as_of)
    ctx = make_run_context(
        _slate_date(slate, as_of),
        as_of,
        fixture=fixture,
        slate_events=slate.events,
        run_started_utc=as_of,
    )
    pipe = NbaPipeline(nba_dir=nba_dir, published_dir=published_dir or nba_dir / "published")
    stages = _capture_stages(bundle, slate, db_path, method)
    result = pipe.run(ctx, stages)
    logger.info(
        "nba_capture",
        run_id=result.run_id,
        status=result.status,
        published=result.published,
        exit_code=result.exit_code,
        withheld=result.withheld_reason,
    )
    return result


def _capture_stages(
    bundle: ingest.RawBundle, slate: ingest.Slate, db_path: Path, method: str
) -> list[Stage]:
    def feeds(ctx: RunContext, writer: RunWriter, state: dict[str, Any]) -> list[StageReceipt]:
        writer.stage_json(
            "raw/outlier_nba_raw.json",
            {
                "schedule": bundle.schedule,
                "player_props": bundle.props,
                "event_markets": bundle.event_markets,
                "event_errors": bundle.event_errors,
                "fetch_started": bundle.fetch_started,
                "fetch_finished": bundle.fetch_finished,
            },
        )
        return ingest.raw_receipts(bundle, slate)

    def normalize(ctx: RunContext, writer: RunWriter, state: dict[str, Any]) -> StageReceipt:
        # Every record is stamped with the fetch start and must precede both the run's
        # cutoff and its own tip; the reader drops (and counts) anything that does not.
        reader = AsOfReader(ctx)
        stamped = [
            {"rec": r, "captured_at": bundle.fetch_started.isoformat(), "tip": r.tip.isoformat()}
            for r in slate.records
        ]
        admitted = [
            row["rec"] for row in reader.admit(stamped, stamp_key="captured_at", tip_key="tip")
        ]
        state["records"] = admitted
        counts = ingest.count_by_kind(admitted)
        writer.stage_json(
            "slate_summary.json",
            {
                "counts": counts,
                "skipped": slate.skipped,
                "rejected_post_cutoff": reader.rejected_post_cutoff,
            },
        )
        return receipt(
            "normalize",
            "OK" if admitted else "EMPTY",
            received=len(admitted),
            reason=None if admitted else "no open NBA outcomes on the slate",
        )

    def shadow_rows(ctx: RunContext, writer: RunWriter, state: dict[str, Any]) -> StageReceipt:
        cap = capture_mod.build_shadow_capture(
            state["records"], captured_at=bundle.fetch_started, method=method
        )
        state["capture"] = cap
        writer.stage_text("shadow_candidates.csv", capture_mod.rows_to_csv(cap.rows))
        writer.stage_text(
            "capture_summary.json", capture_mod.capture_summary_json(cap, {"run_id": ctx.run_id})
        )
        return receipt("shadow_rows", "OK" if cap.rows else "EMPTY", received=len(cap.rows))

    def ledger(ctx: RunContext, writer: RunWriter, state: dict[str, Any]) -> StageReceipt:
        prior = failing(state["receipts"])
        if prior:
            return receipt(
                "ledger_capture", "EMPTY", reason=f"skipped: {len(prior)} required stage(s) not OK"
            )
        if not ctx.publishes:
            return receipt(
                "ledger_capture", "EMPTY", reason=f"skipped: {ctx.mode} run is bundle-only"
            )
        cap = state["capture"]
        if not cap.rows:
            return receipt("ledger_capture", "EMPTY", reason="no rows to record")
        with tempfile.TemporaryDirectory(prefix="nba-capture-") as tmp:
            stats = capture_mod.write_to_ledger(
                cap.rows,
                cap.method_probs,
                db_path=db_path,
                work_dir=Path(tmp),
                recorded_path=writer.run_dir,
            )
        return receipt("ledger_capture", "OK", received=stats["snapshots"])

    return [
        Stage("feeds", True, feeds),
        Stage("normalize", True, normalize),
        Stage("shadow_rows", True, shadow_rows),
        Stage("ledger_capture", True, ledger),
    ]


def run_settle(db_path: Path, *, lookback_days: int = 3) -> dict[str, Any]:
    from outlier_nba.track.settle import settle_nba

    return settle_nba(db_path, lookback_days=lookback_days)


def _today_et() -> str:
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("America/New_York")).date().isoformat()


def _refresh_store(args: argparse.Namespace, day: str) -> int | None:
    """Refresh recent ESPN results and install the rebuilt store; an exit code means stop."""
    from datetime import date

    from outlier_nba.ingest import espn

    cache = espn.EspnCache(args.cache_dir or espn.default_cache_dir())
    try:
        refreshed = espn.refresh_recent(cache, date.fromisoformat(day))
    except espn.BlockedError as exc:
        print(f"blocked: {exc} (stopped; the existing store is used as is)")
        refreshed = {}
    with tempfile.TemporaryDirectory(prefix="nba-store-") as tmp:
        built = Path(tmp) / "nba_games.sqlite3"
        espn.build_store(cache, built)
        if built.exists() and not args.store.exists():
            held = espn.store_counts(built)["games"]
            if held < espn.MIN_BOOTSTRAP_GAMES:
                # a few refreshed days are not a history; installing them would mask the gap
                print(
                    f"history_missing: the cache holds {held} games and there is no "
                    f"installed store (need {espn.MIN_BOOTSTRAP_GAMES}); {espn.BOOTSTRAP_HINT}"
                )
                return 3
        try:
            espn.install_store(built, args.store)
        except espn.StoreRegressionError as exc:
            # a cleared or partial cache must never shrink the installed history
            print(f"store_not_replaced: {exc}")
    logger.info("nba_ratings_refreshed", **refreshed)
    return None


def run_ratings(args: argparse.Namespace) -> int:
    """Refresh recent results, rebuild the store, fit the team model as of ``--date``."""
    from outlier_nba import team_run

    day = args.date or _today_et()
    if not args.no_refresh:
        stop = _refresh_store(args, day)
        if stop is not None:
            return stop
    params, source = team_run.load_params()
    try:
        state = team_run.compute_team_state(
            team_run.load_store_games(args.store),
            day,
            params,
            source,
            feed_receipt=team_run.load_feed_receipt(args.cache_dir),
        )
    except team_run.TeamStateError as exc:
        print(f"team_state_unavailable: {exc}")
        return 3
    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    table = team_run.ratings_rows(state)
    (out_dir / f"team_ratings_{day}.csv").write_text(
        team_run.rows_to_csv(table, list(table[0])), encoding="utf-8"
    )
    summary = team_run.state_summary(state)
    (out_dir / f"team_model_state_{day}.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8"
    )
    print(json.dumps(summary, sort_keys=True))
    return EXIT_OK


MIN_SLATE_DRAWS = 1_000  # below this the per-game probabilities are mostly sampling noise


def _slate_team_state(args: argparse.Namespace, day: str):
    """Team state for the slate, or an exit code (3) with a hint when it is unavailable."""
    from outlier_nba import team_run

    params, source = team_run.load_params()
    try:
        return team_run.compute_team_state(
            team_run.load_store_games(args.store),
            day,
            params,
            source,
            feed_receipt=team_run.load_feed_receipt(args.cache_dir),
        )
    except team_run.TeamStateError as exc:
        print(f"team_state_unavailable: {exc}")
        print(
            f"hint: slate reads --store {args.store} and --cache-dir {args.cache_dir}; "
            "`backfill` and `ratings` default to different locations, so pass the same "
            "--store/--cache-dir to all three"
        )
        return 3


def _slate_injuries(espn_notes: dict, games: list) -> tuple[dict, dict]:
    """ESPN listings with Outlier's ranked listings laid over them, plus a receipt.

    F10 needs to know who is hurt, not only that someone is: Outlier ranks each injured player.
    Any failure here (no session, schedule or team fetch error) leaves that team on ESPN's
    unranked listings, which block exactly as before, so a feed problem never loosens F10.
    """
    from outlier_nba.ingest import outlier_injuries, pregame_odds

    slate_teams = {t for g in games for t in (g.home, g.away)}
    receipt: dict = {"source": "espn_only", "answered": [], "failed": [], "error": None}
    try:
        client = pregame_odds._client()
        ids = outlier_injuries.team_ids_from_schedule(client.fetch_schedule("NBA"))
        wanted = {code: ids[code] for code in slate_teams if code in ids}
        notes, failed = outlier_injuries.fetch_injury_notes(client, wanted)
    except Exception as exc:  # no session, network or schedule failure: keep ESPN's blanket rule
        receipt["error"] = f"{type(exc).__name__}: {exc}"
        return espn_notes, receipt
    receipt.update(
        source="outlier_ranked" if notes else "espn_only",
        answered=sorted(notes),
        failed=sorted(failed + [c for c in slate_teams if c not in ids]),
        players={
            code: [
                {"player": n.player, "status": n.status, "priority": n.priority}
                for n in listing
            ]
            for code, listing in notes.items()
        },
    )
    return outlier_injuries.merge_injuries(espn_notes, notes), receipt


def _watch_injury_feed(board: dict[str, Any], raw: dict[str, Any]) -> dict[str, list]:
    """Outlier listings laid over ESPN, the feed the slate refresh models.

    Polling ESPN alone misses an Outlier-only scratch and still refreshes on a
    scratch Outlier has cleared, so the alert can name a player the rebuild
    treats as active.
    """
    from outlier_nba.ingest import espn_slate

    games, _skipped = espn_slate.parse_slate(board)
    notes = espn_slate.parse_injuries(raw, espn_slate.team_names(board))
    merged, _receipt = _slate_injuries(notes, games)
    return merged


def _slate_ctg_impact(injuries: dict, games: list, *, day: str = "") -> dict:
    """CTG on/off + lineup/minutes injury impact per slate team."""
    from outlier_nba import slate_report
    from outlier_nba.ingest import ctg_hub, ctg_onoff
    from outlier_nba.lineup_injury_model import augment_ctg_impact_with_lineups

    slate_teams = {t for g in games for t in (g.home, g.away)}
    try:
        receipt = ctg_onoff.slate_receipt(
            ctg_hub.nba_root(),
            {code: injuries.get(code, []) for code in sorted(slate_teams)},
            now=_utc_now(),
            fresh_hours=slate_report.SlateConfig().fresh_injury_hours,
        )
    except Exception as exc:  # shadow only: a hub or parse problem must not stop the slate
        receipt = {"source": "ctg_onoff_shadow", "teams": {}, "error": f"{type(exc).__name__}: {exc}"}
    if day:
        try:
            receipt = augment_ctg_impact_with_lineups(receipt, injuries, day=day)
        except Exception as exc:
            receipt["lineup_model_error"] = f"{type(exc).__name__}: {exc}"
    return receipt


def _slate_player_report(result, cache_dir, price_audit: dict) -> dict:
    """Player projections plus the Outlier prop board; either stage may fail on its own."""
    from outlier_nba.player_model import build_player_report
    from outlier_nba.player_props import price_outlier_props

    try:
        players = build_player_report(result, cache_dir, outlier_props=price_audit)
    except Exception as exc:  # Keep the existing team report available on a shadow-stage failure.
        print(f"Player projections unavailable: {exc}", file=sys.stderr)
        return {"status": "unavailable", "rows": [], "error": type(exc).__name__}
    if isinstance(players, dict):
        try:
            players["prop_board"] = price_outlier_props(players, price_audit)
        except Exception as exc:  # Pricing is shadow too: keep the projections it priced against.
            print(f"Player prop board unavailable: {exc}", file=sys.stderr)
            players["prop_board"] = {"status": "unavailable", "error": type(exc).__name__}
    return players


def _slate_summary(result, report: Path, data: Path) -> str:
    plays = [c for c in result.candidates if c.units > 0]
    return json.dumps(
        {
            "day": result.day,
            "games": len(result.projections),
            "candidates": len(result.candidates),
            "bets": len(plays),
            "units": sum(c.units for c in plays),
            "report": str(report),
            "json": str(data),
            "not_simulated": list(result.skipped),
        },
        sort_keys=True,
    )


def run_slate_cmd(args: argparse.Namespace) -> int:
    """Simulate today’s slate with Outlier prices and an ESPN game-line fallback."""
    from outlier_nba import slate_report
    from outlier_nba.ingest import espn, espn_slate, pregame_odds

    if args.draws < MIN_SLATE_DRAWS:
        print(f"refused: --draws must be at least {MIN_SLATE_DRAWS} (got {args.draws})")
        return 2
    day = args.date or _today_et()
    out_dir = _bundle_root(args.out_dir, data_dirs.reports_dir)
    if out_dir is None:
        return 2
    try:
        board = espn_slate.fetch_scoreboard(day)
    except espn.EspnError as exc:  # BlockedError (403/429) is one: stop rather than retry
        print(f"blocked: schedule unavailable ({exc}); nothing written")
        return 4
    observed = _utc_now()
    games, skipped = espn_slate.parse_slate(board)
    games = [
        dataclasses.replace(g, lines=dataclasses.replace(g.lines, captured_at=observed.isoformat()))
        if g.lines is not None else g
        for g in games
    ]
    if not games:
        print(json.dumps({"no_games": day, "skipped": skipped}))
        return EXIT_OK
    games, price_audit = pregame_odds.capture(games, clock=_utc_now)
    price_path = out_dir / f"market_prices_{day}_{observed:%H%M%S%f}UTC.json"
    out_dir.mkdir(parents=True, exist_ok=True)
    price_path.write_text(json.dumps(price_audit, indent=1), encoding="utf-8")
    print(f"Price capture receipt: {price_path}", file=sys.stderr)
    if not args.no_refresh:
        stop = _refresh_store(args, day)
        if stop is not None:
            return stop
    try:
        injuries_raw = espn_slate.fetch_injuries()
    except espn.EspnError:
        injuries_raw = {}  # the report's injury gate blocks all bets on an unavailable feed
    state = _slate_team_state(args, day)
    if isinstance(state, int):
        return state
    injuries, injury_receipt = _slate_injuries(
        espn_slate.parse_injuries(injuries_raw, espn_slate.team_names(board)), games
    )
    ctg_impact = _slate_ctg_impact(injuries, games, day=day)
    slate_teams = {t for g in games for t in (g.home, g.away)}
    result = slate_report.run_slate(
        state,
        games,
        injuries,
        now=_utc_now(),
        day=day,
        cfg=slate_report.SlateConfig(n_draws=args.draws, apply_rest=True),
        skipped=tuple(f"event {e}: unresolved team" for e in skipped),
        # Outlier answering for every slate team is a usable feed even when ESPN's is empty.
        injuries_verified=espn_slate.injury_feed_usable(injuries_raw)
        or slate_teams <= set(injury_receipt["answered"]),
        ctg_impact=ctg_impact,
    )
    from dataclasses import replace

    from outlier_nba.game_scripts import build_game_scripts
    from outlier_nba.prop_over_staple import build_top_prop_overs

    players = _slate_player_report(
        result, args.cache_dir or espn.default_cache_dir(), price_audit
    )
    try:
        top_props = build_top_prop_overs(price_audit, result)
    except Exception as exc:
        print(f"Top player prop overs unavailable: {exc}", file=sys.stderr)
        top_props = ()
    alerts = tuple(getattr(args, "injury_alerts", ()) or ())
    result = replace(result, player_report=players, injury_alerts=alerts, top_prop_overs=top_props)
    try:
        scripts = build_game_scripts(result)
    except Exception as exc:
        print(f"Game scripts unavailable: {exc}", file=sys.stderr)
        scripts = ()
    result = replace(result, game_scripts=scripts)
    report, data = slate_report.write_outputs(result, out_dir)
    if getattr(args, "_last_outputs", None) is not None:
        args._last_outputs["report"] = report
        args._last_outputs["data"] = data
        args._last_outputs["result"] = result
    for name, payload in (
        ("espn_scoreboard", board),
        ("espn_injuries", injuries_raw),
        ("outlier_injuries", injury_receipt),
        ("ctg_onoff_impact", ctg_impact),
    ):
        raw = out_dir / f"{name}_{day}_{slate_report.run_stamp(result)}.json"
        raw.write_text(json.dumps(payload), encoding="utf-8")
    print(_slate_summary(result, report, data))
    return EXIT_OK


def run_watch_injuries_cmd(args: argparse.Namespace) -> int:
    """Poll ESPN injuries, auto-refresh the slate on material scratches, and notify via Toast."""
    from zoneinfo import ZoneInfo

    from outlier_nba import injury_watch, slate_report
    from outlier_nba.ingest import espn_slate

    day = args.date or _utc_now().astimezone(ZoneInfo("America/New_York")).date().isoformat()
    out_dir = args.out_dir or data_dirs.reports_dir()

    def _fetch_injuries() -> dict[str, list[espn_slate.InjuryNote]]:
        board = espn_slate.fetch_scoreboard(day)
        raw = espn_slate.fetch_injuries()
        return _watch_injury_feed(board, raw)

    held: dict[str, Any] = {}

    def _refresh_slate(alerts: tuple[dict[str, Any], ...]) -> tuple[Path, Path]:
        if "result" not in held:
            slate_args = argparse.Namespace(
                date=day,
                draws=args.draws,
                no_refresh=False,
                store=args.store,
                cache_dir=args.cache_dir,
                out_dir=out_dir,
                injury_alerts=(),
                _last_outputs=held,
            )
            code = run_slate_cmd(slate_args)
            if code != EXIT_OK or "result" not in held:
                raise RuntimeError(f"slate refresh failed with exit code {code}")
        if alerts:
            # Same run_utc, so this replaces the report from the run above.
            result = dataclasses.replace(held["result"], injury_alerts=alerts)
            report, data = slate_report.write_outputs(result, out_dir)
            held["report"] = report
            held["data"] = data
        return held["report"], held["data"]

    watch_res = injury_watch.run_injury_watch(
        day,
        reports_dir=out_dir,
        fetch_injuries_fn=_fetch_injuries,
        refresh_slate_fn=_refresh_slate,
        enable_toast=not args.no_toast,
    )
    if watch_res.triggered:
        import subprocess

        pregame_script = (
            Path.home()
            / ".gemini"
            / "config"
            / "skills"
            / "nba-master-betting-pipeline"
            / "scripts"
            / "generate_scheduled_pregame.py"
        )
        if pregame_script.is_file():
            subprocess.run(
                [
                    sys.executable,
                    str(pregame_script),
                    "--date",
                    day,
                    "--draws",
                    str(args.draws),
                ],
                check=False,
            )
    print(json.dumps(dataclasses.asdict(watch_res), sort_keys=True, default=str))
    return EXIT_OK


def run_team(args: argparse.Namespace) -> int:
    from outlier_nba import team_run

    try:
        client = ingest.session_client()
    except Exception as exc:
        print(f"auth_required: {exc}")
        return 1
    nba_dir = _bundle_root(args.nba_dir, data_dirs.team_bundle_root)
    if nba_dir is None:
        return 2
    result = team_run.run_team_shadow(
        client,
        games_loader=lambda: team_run.load_store_games(args.store),
        nba_dir=nba_dir,
        fixture=args.fixture,
        slate_date=args.date,
        n_draws=args.draws,
        horizon_hours=args.horizon_hours,
        ledger_db=None if args.no_ledger else args.db,
    )
    print(
        json.dumps(
            {**dataclasses.asdict(result), "receipts": [r.to_dict() for r in result.receipts]},
            default=str,
            sort_keys=True,
        )
    )
    return result.exit_code


def run_sbro_fetch(args: argparse.Namespace) -> int:
    from outlier_nba.ingest import espn, sbro

    first, _, last = str(args.seasons).partition(":")
    made = sbro.fetch_seasons(espn.seasons_between(first, last or first))
    print(json.dumps({"requested": made, "cache": str(sbro.cache_dir())}))
    return EXIT_OK


EXIT_NO_HUB = 5


def run_ctg_sync(args: argparse.Namespace) -> int:
    """Copy CTG game logs from the NBA Drive hub into the local store (hub is read-only)."""
    import sqlite3

    from outlier_nba.ingest import ctg, ctg_hub

    root = args.nba_root or ctg_hub.nba_root()
    if not root.is_dir():
        print(json.dumps({"error": f"NBA_ROOT not found: {root} (is the Drive mounted?)"}))
        return EXIT_NO_HUB
    store = args.store or ctg.default_store()
    if store.resolve().is_relative_to(root.resolve()):
        print(json.dumps({"error": f"store {store} is inside NBA_ROOT; the hub is read-only"}))
        return 2
    store.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(store, timeout=30)  # wait out a concurrent sync
    try:
        ctg.ensure_schema(conn)
        report = ctg_hub.sync_from_hub(conn, root, season=args.season)
    finally:
        conn.close()

    def _rel(path: Path) -> str:
        return path.relative_to(root).as_posix()

    print(
        json.dumps(
            {
                "nba_root": str(root),
                "store": str(store),
                "counts": report.counts,
                "rejected_mislabeled": [
                    {"file": _rel(f.path), "claimed": f.claimed_team, "actual": f.actual}
                    for f in report.files
                    if f.outcome == "rejected_mislabeled"
                ],
                "skipped_unusable": [
                    {"file": _rel(f.path), "reason": f.detail}
                    for f in report.files
                    if f.outcome == "skipped_unusable"
                ],
            },
            indent=1,
        )
    )
    return EXIT_OK  # rejections are data-quality findings, not failures


def run_backtest_cmd(args: argparse.Namespace) -> int:
    from outlier_nba import team_run
    from outlier_nba.ingest import espn
    from outlier_nba.ratings.model import TeamParams
    from outlier_nba.track import backtest

    first, _, last = str(args.seasons).partition(":")
    games = team_run.load_store_games(args.store)
    market_lines = None
    sbro_report = None
    if args.sbro:
        from outlier_nba.ingest import sbro

        market_lines, sbro_report = sbro.load_market(
            espn.seasons_between(first, last or first), games
        )
        problems = sbro.coverage_problems(sbro_report, args.min_season_games)
        if problems and (not market_lines or not args.allow_partial):
            print("closing_lines_unavailable: " + "; ".join(problems))
            return 6  # a run asked to compare with the market must not pass without doing so
        sbro_report["coverage_problems"] = problems
    elif args.closing_csv is not None:
        from outlier_nba.market import closing

        market_lines = closing.lines_from_csv(args.closing_csv)
        if not market_lines:
            print(f"closing_lines_unavailable: no usable rows in {args.closing_csv}")
            return 6
    alt_eff = None
    ctg_report = None
    if args.ctg_store is not None:
        from outlier_nba import ctg_cli

        alt_eff, ctg_report, code = ctg_cli.alt_eff_from_store(
            args.ctg_store,
            games,
            espn.seasons_between(first, last or first),
            min_season_games=args.min_season_games,
            allow_partial=args.allow_partial,
        )
        if code is not None:
            return code
    report = backtest.run_backtest(
        games,
        first_scored=first,
        last_scored=last or first,
        alt_eff=alt_eff,
        market_lines=market_lines,
        tune_season=args.tune_season,
        n_draws=args.draws,
        tune_params=not args.no_tune,
        start_params=TeamParams.from_dict(team_run.load_params()[0].to_dict()),
    )
    if market_lines is not None:
        compared = report.get("market_lines") or {}
        if not compared.get("available") or not compared.get("n"):
            # lines were supplied but none matched a scored game: nothing was compared
            note = compared.get("note", "no scored game has a closing line")
            print(f"closing_lines_unavailable: {note}")
            return 6
    report["coverage"] = espn.coverage_report(args.store)
    if ctg_report is not None:
        report["ctg_join"] = ctg_report
    args.out.parent.mkdir(parents=True, exist_ok=True)  # before either output is written
    if sbro_report is not None:
        report["sbro_join"] = sbro_report
        manifest = args.out.with_name("sbro_manifest.json")
        manifest.write_text(json.dumps(sbro_report, indent=2, sort_keys=True), encoding="utf-8")
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True, default=str), encoding="utf-8")
    if args.write_config and not args.no_tune:
        team_run.MODEL_CONFIG_PATH.write_text(
            json.dumps(
                {
                    "params": report["params"],
                    "tuned_on_through": args.tune_season,
                    "scored_window": report["scored_seasons"],
                },
                indent=2,
                sort_keys=True,
            )  # fmt: skip
            + "\n",
            encoding="utf-8",
        )
    print(f"wrote {args.out}")
    return EXIT_OK


def run_promote(args: argparse.Namespace) -> int:
    """Evidence from settled shadow outcomes; the evaluator alone decides (and writes)."""
    from outlier_nba.track import evidence as ev_mod
    from outlier_nba.track import promotion

    evidence = ev_mod.build_evidence(args.db)
    if not evidence:
        print(json.dumps({"families": 0, "note": "no settled model forecasts in the ledger yet"}))
        return EXIT_OK
    decide = promotion.evaluate if args.apply else promotion.preview
    decisions = decide(evidence, args.config or promotion.DEFAULT_PATH)
    print(
        json.dumps(
            {"applied": args.apply, "evidence": ev_mod.describe(evidence), "decisions": decisions},
            sort_keys=True,
            default=str,
        )
    )
    return EXIT_OK


def run_gate_status(args: argparse.Namespace) -> int:
    """Per-family promotion-gate status. Read-only: reads a temp copy, writes nothing."""
    from outlier_nba.track import gate_report

    if not args.db.exists():
        print(f"ledger not found: {args.db}")
        return 2
    gates = gate_report.build_gates(args.db, args.config)
    if args.json:
        print(json.dumps(gate_report.to_payload(gates), sort_keys=True, default=str))
    else:
        print(gate_report.format_gates(gates))
    return EXIT_OK


def _bundle_root(explicit: Path | None, default: Callable[[], Path]) -> Path | None:
    """The explicit ``--nba-dir`` or the durable default; None (with a message) if refused."""
    if explicit is not None:
        return explicit
    try:
        return default()
    except data_dirs.NonDurableLocationError as exc:
        print(f"refused: {exc}")
        return None


def run_backfill_model_probs(args: argparse.Namespace) -> int:
    """Recover model-row keys from run bundles. Dry run unless ``--apply`` with ``--out``."""
    from outlier_nba.track import backfill as bf

    if not args.db.exists():
        print(f"ledger not found: {args.db}")
        return 2
    if args.apply and args.out is None:
        print(
            "--apply requires --out (a copy outside the repository; the original is never written)"
        )
        return 2
    try:
        roots = args.bundles or [data_dirs.team_bundle_root()]
        result = bf.backfill(args.db, roots, out=args.out, apply=args.apply)
    except (bf.UnsafeOutputError, data_dirs.NonDurableLocationError) as exc:
        print(f"refused: {exc}")
        return 2
    print(json.dumps(bf.describe(result), sort_keys=True))
    return EXIT_OK


def run_backfill(args: argparse.Namespace) -> int:
    """Network stages fill the cache; ``build`` builds in local temp, then installs + verifies."""
    from outlier_nba.ingest import espn

    cache = espn.EspnCache(args.cache_dir or espn.default_cache_dir())
    first, _, last = str(args.seasons).partition(":")
    seasons = espn.seasons_between(first, last or first)
    stages = ["scoreboard", "summary", "build"] if args.stage == "all" else [args.stage]
    for stage in stages:
        if stage == "build":
            break
        try:
            result = espn.run_fetch(stage, seasons, cache)
            print(json.dumps(result if len(stages) == 1 else {stage: result}, sort_keys=True))
        except espn.BlockedError as exc:
            print(f"blocked: {exc} (stopped; rerun later, the cache keeps what was fetched)")
            return 4
    if "build" not in stages:
        return EXIT_OK
    with tempfile.TemporaryDirectory(prefix="nba-store-") as tmp:
        built = Path(tmp) / "nba_games.sqlite3"
        espn.build_store(cache, built)
        try:
            final = espn.install_store(built, args.store)
        except espn.StoreRegressionError as exc:
            print(f"store_not_replaced: {exc}")
            return 5
    print(
        json.dumps(
            {"installed": str(args.store), **final, **espn.coverage_report(args.store)},
            sort_keys=True,
            default=str,
        )
    )
    return EXIT_OK


def run_player_boxes(args: argparse.Namespace) -> int:
    """Fetch ESPN player box scores for cached final games, then upsert them into the store.

    With ``--season`` it first caches any missing scoreboard day before today (ET). Resumable:
    cached boxes are skipped, and a 403/429 stops the run with the cache intact.
    """
    from outlier_nba.ingest import espn, espn_players

    cache = espn.EspnCache(args.cache_dir or espn.default_cache_dir())
    throttle = espn.Throttle()
    try:
        if args.season:  # finished days only: a cached unfinished day would go stale
            today = _today_et().replace("-", "")
            days = [d for d in espn.season_dates(args.season) if d < today]
            espn.fetch_scoreboards(days, cache, espn.http_fetch, throttle)
        todo = espn_players.pending_player_box_ids(cache, args.season)
        if args.limit:
            todo = todo[: args.limit]
        made = espn_players.fetch_player_boxes(todo, cache, espn.http_fetch, throttle)
    except espn.BlockedError as exc:
        print(f"blocked: {exc} (stopped; rerun later, the cache keeps what was fetched)")
        return 4
    db = args.db or data_dirs.data_dir() / "store" / "nba_player_boxes.sqlite3"
    built = espn_players.build_player_store(cache, db, args.season)
    print(
        json.dumps(
            {
                "requested": made,
                "pending_before": len(todo),
                "built": built,
                "store": espn_players.store_counts(db),
                "empty_boxes": espn_players.missing_boxes(cache, args.season),
                "db": str(db),
            },
            sort_keys=True,
        )
    )
    return EXIT_OK


def run_onoff_backtest(args: argparse.Namespace) -> int:
    """Test the CTG on/off injury signal against who actually played (read-only, shadow)."""
    from outlier_nba import backtest_onoff
    from outlier_nba.ingest import ctg_hub

    db = args.db or data_dirs.data_dir() / "store" / "nba_player_boxes.sqlite3"
    if not Path(db).exists():
        print(f"no player box store at {db}; run player-boxes --season {args.season} first")
        return 2
    root = args.nba_root or ctg_hub.nba_root()
    diffs = (
        backtest_onoff.snapshot_diffs(root)
        if args.diff_source == "snapshot"
        else backtest_onoff.prior_season_diffs(root)
    )
    result = backtest_onoff.run_backtest(
        db, args.season, diffs, diff_source=args.diff_source, rule=args.rule
    )
    print(json.dumps(result, sort_keys=True, indent=2))
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NBA shadow capture and settlement")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("capture", "settle"):
        p = sub.add_parser(name)
        p.add_argument(
            "--db",
            type=Path,
            default=paths.FEEDBACK_DB_PATH,
            help="feedback ledger (default: the shared ledger, D3)",
        )
    sub.choices["capture"].add_argument(
        "--nba-dir", type=Path, default=None, help="bundle root (default: durable bundles/capture)"
    )
    sub.choices["capture"].add_argument(
        "--fixture", action="store_true", help="treat the run as a fixture run (publishes)"
    )
    sub.choices["capture"].add_argument(
        "--only-if-due",
        action="store_true",
        help="skip unless a tip within 30 min lacks a capture in its 60-min verified-close "
        "window, or the slate is >12h stale (scheduler use)",
    )
    sub.choices["settle"].add_argument(
        "--lookback-days",
        type=int,
        default=3,
        help=(
            "recent window in days when it already covers every unsettled tip "
            "(default 3). Older unsettled tips are still graded, 30 days at a time"
        ),
    )
    bf = sub.add_parser("backfill", help="cache + store historical NBA results (ESPN public JSON)")
    bf.add_argument("--seasons", default="2016-17:2025-26", help="FIRST:LAST season labels")
    bf.add_argument(
        "--stage",
        choices=["scoreboard", "summary", "build", "all"],
        required=True,
        help="'all' runs scoreboard, summary and build in order (each stage resumes)",
    )
    bf.add_argument("--cache-dir", type=Path, default=None)
    bf.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    pb = sub.add_parser(
        "player-boxes", help="cache + store ESPN player box scores (who played, who did not)"
    )
    pb.add_argument("--season", default=None, help="season label such as 2026-27 (default: all)")
    pb.add_argument("--limit", type=int, default=0, help="fetch at most this many games")
    pb.add_argument("--cache-dir", type=Path, default=None)
    pb.add_argument("--db", type=Path, default=None, help="default: <data dir>/store")
    ob = sub.add_parser(
        "onoff-backtest", help="test the CTG on/off injury signal against who actually played"
    )
    ob.add_argument("--season", default="2026-27")
    ob.add_argument("--db", type=Path, default=None, help="default: <data dir>/store")
    ob.add_argument("--nba-root", type=Path, default=None, help="hub root (default: from config)")
    ob.add_argument(
        "--diff-source", choices=["prior", "snapshot"], default="prior",
        help="prior = last season's table (point-in-time safe); snapshot = today's (leaky)",
    )  # fmt: skip
    ob.add_argument(
        "--rule", choices=["strict", "loose"], default="strict",
        help="strict = 15+ mpg, no back-to-back second nights, no coach's decisions",
    )  # fmt: skip
    rt = sub.add_parser("ratings", help="refresh results and fit team ratings as of a date")
    rt.add_argument("--date", default=None, help="slate date YYYY-MM-DD (default: today, ET)")
    rt.add_argument("--no-refresh", action="store_true", help="skip the ESPN refresh")
    rt.add_argument("--cache-dir", type=Path, default=None)
    rt.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    rt.add_argument("--out-dir", type=Path, default=DEFAULT_NBA_DIR / "model")
    rn = sub.add_parser("run", help="price the slate from the team model (SHADOW rows only)")
    rn.add_argument("--date", default=None, help="slate date YYYY-MM-DD (default: first tip, ET)")
    rn.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    rn.add_argument(
        "--nba-dir", type=Path, default=None, help="bundle root (default: durable bundles/team)"
    )
    rn.add_argument("--draws", type=int, default=20_000)
    rn.add_argument(
        "--horizon-hours", type=float, default=36.0, help="price only games starting this soon"
    )
    rn.add_argument("--fixture", action="store_true")
    rn.add_argument("--db", type=Path, default=paths.FEEDBACK_DB_PATH, help="ledger for model rows")
    rn.add_argument(
        "--no-ledger", action="store_true", help="bundle only; do not record in the ledger"
    )
    sl = sub.add_parser(
        "slate", help="today's slate: simulate, price single-book ESPN lines, gate, write a report"
    )
    sl.add_argument("--date", default=None, help="slate date YYYY-MM-DD (default: today, ET)")
    sl.add_argument("--draws", type=int, default=50_000, help="simulations per game")
    sl.add_argument("--no-refresh", action="store_true", help="skip the ESPN results refresh")
    sl.add_argument("--store", type=Path, default=None, help="default: <data dir>/store")
    sl.add_argument("--cache-dir", type=Path, default=None, help="default: <data dir>/cache")
    sl.add_argument("--out-dir", type=Path, default=None, help="default: <data dir>/reports")
    wi = sub.add_parser(
        "watch-injuries",
        help="poll injuries for material scratches, auto-refresh slate, and send Toast alert",
    )
    wi.add_argument("--date", default=None, help="slate date YYYY-MM-DD (default: today, ET)")
    wi.add_argument("--draws", type=int, default=50_000, help="simulations per game")
    wi.add_argument("--store", type=Path, default=None, help="default: <data dir>/store")
    wi.add_argument("--cache-dir", type=Path, default=None, help="default: <data dir>/cache")
    wi.add_argument("--out-dir", type=Path, default=None, help="default: <data dir>/reports")
    wi.add_argument("--no-toast", action="store_true", help="skip Windows Toast notification")
    pm = sub.add_parser("promote", help="build promotion evidence from settled shadow outcomes")
    pm.add_argument("--db", type=Path, default=paths.FEEDBACK_DB_PATH)
    pm.add_argument("--apply", action="store_true", help="let the evaluator write the decision")
    pm.add_argument("--config", type=Path, default=None, help="promotion file (default: config/)")
    gs = sub.add_parser("gate-status", help="read-only promotion-gate status per market family")
    gs.add_argument("--db", type=Path, default=paths.FEEDBACK_DB_PATH)
    gs.add_argument("--config", type=Path, default=None, help="promotion file (read only)")
    gs.add_argument("--json", action="store_true", help="machine-readable output")
    bm = sub.add_parser(
        "backfill-model-probs", help="recover market_id/side on old model rows from run bundles"
    )
    bm.add_argument("--db", type=Path, default=paths.FEEDBACK_DB_PATH)
    bm.add_argument(
        "--bundles",
        type=Path,
        action="append",
        default=[],
        help="bundle root (repeatable; default: the durable bundles/team root)",
    )
    bm.add_argument(
        "--apply", action="store_true", help="write the result to --out (default: dry run)"
    )
    bm.add_argument("--out", type=Path, default=None, help="new ledger copy (never the original)")
    bk = sub.add_parser("backtest", help="walk-forward backtest of the team model")
    bk.add_argument("--seasons", default="2018-19:2025-26", help="scoring window FIRST:LAST")
    bk.add_argument("--tune-season", default="2017-18", help="last season used for tuning")
    bk.add_argument("--no-tune", action="store_true")
    bk.add_argument("--sbro", action="store_true", help="compare with cached SBRO closing lines")
    bk.add_argument(
        "--closing-csv", type=Path, default=None, help="closing lines from a CSV instead"
    )
    bk.add_argument("--min-season-games", type=int, default=400, help="matched games per season")
    bk.add_argument(
        "--allow-partial", action="store_true", help="proceed despite coverage problems"
    )
    bk.add_argument(
        "--ctg-store",
        type=Path,
        default=None,
        help="fit the ridge on the CTG garbage-filtered target from this store (default: ESPN)",
    )
    sf = sub.add_parser("sbro-fetch", help="cache SBRO season pages (private research only)")
    sf.add_argument("--seasons", default="2018-19:2022-23", help="FIRST:LAST season labels")
    cs = sub.add_parser("ctg-sync", help="import CTG game logs from the NBA Drive hub (read-only)")
    cs.add_argument("--nba-root", type=Path, default=None, help="default: NBA_ROOT env or Drive")
    cs.add_argument("--season", default=None, help="only files of this season, e.g. 2025-26")
    cs.add_argument("--store", type=Path, default=None, help="default: %%LOCALAPPDATA%% cache")
    ci = sub.add_parser("ctg-import", help="import hand-downloaded CTG files into the local store")
    ci.add_argument("files", nargs="+", type=Path, help="FOURFACTORS/SUMMARY csv, or a game log")
    ci.add_argument("--season", default=None, help="default: the season of today's Eastern date")
    ci.add_argument("--as-of", default=None, help="aware ISO time of download (default: mtime)")
    ci.add_argument("--team", default=None, help="the files are this team's JSON game logs")
    ci.add_argument("--store", type=Path, default=None, help="default: %%LOCALAPPDATA%% cache")
    ss = sub.add_parser(
        "ctg-summary-sync", help="import CTG Game Summary emails from the NBA Drive hub (read-only)"
    )
    ss.add_argument("--nba-root", type=Path, default=None, help="default: NBA_ROOT env or Drive")
    ss.add_argument("--store", type=Path, default=None, help="default: %%LOCALAPPDATA%% cache")
    sc = sub.add_parser(
        "ctg-summary-closing", help="write CTG's quoted spreads for ESPN games to a CSV"
    )
    sc.add_argument("--out", type=Path, required=True)
    sc.add_argument("--store", type=Path, default=None, help="default: %%LOCALAPPDATA%% cache")
    sc.add_argument("--espn-store", type=Path, default=None, help="default: the slate games store")
    sc.add_argument("--as-of", default=None, help="aware ISO time; only emails received before it")
    sm = sub.add_parser(
        "ctg-summary-minutes",
        help="tag settled NBA props with CTG minutes flags (read-only post-game diagnostic)",
    )
    sm.add_argument("--store", type=Path, default=None, help="default: %%LOCALAPPDATA%% cache")
    sm.add_argument("--ledger", type=Path, default=None, help="default: the feedback ledger")
    sm.add_argument("--since", default=None, help="YYYY-MM-DD, Eastern game date")
    sm.add_argument("--out", type=Path, default=None, help="JSON file (default: print)")
    sb = sub.add_parser(
        "ctg-summary-blowout",
        help="walk-forward test: does the spread predict CTG garbage time? (report only)",
    )
    sb.add_argument("--store", type=Path, default=None, help="default: %%LOCALAPPDATA%% cache")
    sb.add_argument("--out", type=Path, default=None, help="JSON file (default: print)")
    sb.add_argument(
        "--drop-null-garbage",
        action="store_true",
        help="drop games with no garbage-time line instead of reading them as none",
    )
    sb.add_argument(
        "--null-audit",
        action="store_true",
        help="instead of the gate: test whether a missing garbage-time line really means none",
    )
    bk.add_argument("--write-config", action="store_true", help="save tuned params to config/")
    bk.add_argument("--draws", type=int, default=4000)
    bk.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    bk.add_argument(
        "--out", type=Path, default=DEFAULT_NBA_DIR / "backtest" / "phase2_backtest.json"
    )
    args = parser.parse_args(argv)

    if args.command == "backfill":
        return run_backfill(args)
    if args.command == "player-boxes":
        return run_player_boxes(args)
    if args.command == "onoff-backtest":
        return run_onoff_backtest(args)
    if args.command == "sbro-fetch":
        return run_sbro_fetch(args)
    if args.command == "ctg-sync":
        return run_ctg_sync(args)
    if args.command == "ctg-import":
        from outlier_nba import ctg_cli

        return ctg_cli.run_ctg_import(args)
    summary_commands = {
        "ctg-summary-sync": "run_summary_sync",
        "ctg-summary-closing": "run_summary_closing",
        "ctg-summary-minutes": "run_summary_minutes",
        "ctg-summary-blowout": "run_summary_blowout",
    }
    if args.command in summary_commands:
        from outlier_nba import ctg_summary_cli

        return int(getattr(ctg_summary_cli, summary_commands[args.command])(args))
    if args.command == "ratings":
        return run_ratings(args)
    if args.command == "slate":
        try:
            args.store = args.store or data_dirs.store_path()
            args.cache_dir = args.cache_dir or data_dirs.espn_cache_dir()
        except data_dirs.NonDurableLocationError as exc:
            print(f"refused: {exc}")
            return 2
        return run_slate_cmd(args)
    if args.command == "watch-injuries":
        try:
            args.store = args.store or data_dirs.store_path()
            args.cache_dir = args.cache_dir or data_dirs.espn_cache_dir()
        except data_dirs.NonDurableLocationError as exc:
            print(f"refused: {exc}")
            return 2
        return run_watch_injuries_cmd(args)
    if args.command == "run":
        if args.fixture and not args.no_ledger and args.db == paths.FEEDBACK_DB_PATH:
            print("--fixture requires an explicit non-default --db (or --no-ledger)")
            return 2
        return run_team(args)
    if args.command == "promote":
        return run_promote(args)
    if args.command == "backfill-model-probs":
        return run_backfill_model_probs(args)
    if args.command == "gate-status":
        return run_gate_status(args)
    if args.command == "backtest":
        return run_backtest_cmd(args)

    if args.command == "settle":
        print(json.dumps(run_settle(args.db, lookback_days=args.lookback_days), sort_keys=True))
        return EXIT_OK

    if args.fixture and args.db == paths.FEEDBACK_DB_PATH:
        # fixture runs publish, so they must never write the shared ledger
        print("--fixture requires an explicit non-default --db")
        return 2

    if args.only_if_due:
        from outlier_nba.track import due as due_mod

        now = _utc_now()
        due = due_mod.capture_due(args.db, now, last_attempt=due_mod.read_last_attempt(args.db))
        if not due.due:
            print(
                json.dumps(
                    {"skipped": True, **dataclasses.asdict(due)}, default=_iso, sort_keys=True
                )
            )
            return EXIT_OK
        logger.info("nba_capture_due", reason=due.reason)

    try:
        client = ingest.session_client()
    except Exception as exc:
        print(f"auth_required: {exc}")
        return 1
    nba_dir = _bundle_root(args.nba_dir, data_dirs.capture_bundle_root)
    if nba_dir is None:
        return 2
    result = run_capture(client, db_path=args.db, nba_dir=nba_dir, fixture=args.fixture)
    if args.only_if_due and result.exit_code == EXIT_OK:
        due_mod.record_attempt(args.db, now)  # pyright: ignore[reportPossiblyUnboundVariable]
    print(
        json.dumps(
            {**dataclasses.asdict(result), "receipts": [r.to_dict() for r in result.receipts]},
            default=str,
            sort_keys=True,
        )
    )
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
