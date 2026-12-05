"""Rows stored as sport='nba' match the same NBA queries as results._pending_rows."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from outlier_nba.track.capture import link_methods
from outlier_nba.track.clv import verified_close
from outlier_nba.track.due import capture_due
from outlier_nba.track.settle import _oldest_unsettled_start, _result_windows
from outlier_nba.track.views import ensure_nba_schema
from outlier_scrapers import feedback

# settle_nba's default. A tip older than this never enters grading unless the
# oldest-unsettled query moves the window.
_DEFAULT_LOOKBACK_DAYS = 3

TIP = datetime(2026, 10, 21, 23, 30, tzinfo=UTC)
TAKEN = TIP - timedelta(minutes=90)
CLOSE = TIP - timedelta(minutes=30)


def _insert(conn, snapshot_id, sport, captured, tip, event_id, outcome_id):
    conn.execute(
        """
        INSERT INTO market_snapshots (
            snapshot_id, captured_at, sport, event_id, market_id, outcome_id,
            selection, line, price, book, market_type, event_starts_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'sel', '1.5', -110, 'Book', 'GAMELINE', ?, ?)
        """,
        (
            snapshot_id,
            captured.isoformat(),
            sport,
            event_id,
            f"market-{snapshot_id}",
            outcome_id,
            tip.isoformat(),
            captured.isoformat(),
        ),
    )


def _ledger(tmp_path):
    db = tmp_path / "ledger.sqlite3"
    feedback.initialize_database(db)
    with feedback.open_database(db) as conn:
        _insert(conn, "upper", "NBA", TAKEN, TIP, "e-upper", "o-upper")
        _insert(conn, "lower", "nba", TAKEN, TIP, "e-lower", "o-lower")
        _insert(conn, "lower-close", "nba", CLOSE, TIP, "e-lower", "o-lower")
        _insert(conn, "mlb", "MLB", TAKEN, TIP, "e-mlb", "o-mlb")
        ensure_nba_schema(conn)
        conn.execute(
            """
            INSERT INTO nba_model_probs (
                event_id, outcome_id, run_id, as_of, family, market, model_prob, model_weight
            ) VALUES ('e-lower', 'o-lower', 'r1', ?, 'team.ML', 'ML', 0.6, 0.0)
            """,
            ((TAKEN + timedelta(minutes=5)).isoformat(),),
        )
    return db


def test_outcome_eval_counts_a_lowercase_nba_row(tmp_path):
    db = _ledger(tmp_path)
    with sqlite3.connect(db) as conn:
        n = conn.execute("SELECT COUNT(*) FROM nba_outcome_eval").fetchone()[0]
    assert n == 2


def test_model_eval_joins_a_lowercase_nba_row(tmp_path):
    db = _ledger(tmp_path)
    with sqlite3.connect(db) as conn:
        n = conn.execute("SELECT COUNT(*) FROM nba_model_eval").fetchone()[0]
    assert n == 1


def test_verified_close_finds_a_lowercase_nba_row(tmp_path):
    db = _ledger(tmp_path)
    with sqlite3.connect(db) as conn:
        close = verified_close(
            conn,
            {
                "snapshot_id": "lower",
                "event_id": "e-lower",
                "outcome_id": "o-lower",
                "captured_at": TAKEN.isoformat(),
                "event_starts_at": TIP.isoformat(),
            },
        )
    assert close is not None and close.snapshot_id == "lower-close"


def test_capture_due_reads_a_lowercase_nba_row(tmp_path):
    now = datetime(2026, 10, 21, 22, 10, tzinfo=UTC)
    tip = now + timedelta(minutes=25)
    db = tmp_path / "due.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE market_snapshots (sport TEXT, captured_at TEXT, event_starts_at TEXT)"
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES (?, ?, ?)",
            ("nba", (now - timedelta(hours=3)).isoformat(), tip.isoformat()),
        )
    result = capture_due(db, now)
    assert result.due and result.next_tip == tip


def _memory_ledger() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE market_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            sport TEXT NOT NULL,
            event_id TEXT NOT NULL,
            outcome_id TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            event_starts_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE decisions (
            decision_id TEXT PRIMARY KEY,
            snapshot_id TEXT NOT NULL
        );
        CREATE TABLE settlements (
            settlement_id TEXT PRIMARY KEY,
            decision_id TEXT
        );
        """
    )
    return conn


def test_oldest_unsettled_start_includes_lowercase_nba_older_than_lookback():
    now = datetime(2026, 11, 20, 15, tzinfo=UTC)
    tip = now - timedelta(days=10)
    older_mlb = now - timedelta(days=20)
    assert tip < now - timedelta(days=_DEFAULT_LOOKBACK_DAYS)
    conn = _memory_ledger()
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("snap-nba", "nba", "e-nba", "o-nba", tip.isoformat(), tip.isoformat(), tip.isoformat()),
    )
    conn.execute("INSERT INTO decisions VALUES (?, ?)", ("dec-nba", "snap-nba"))
    conn.execute(
        "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "snap-mlb",
            "MLB",
            "e-mlb",
            "o-mlb",
            older_mlb.isoformat(),
            older_mlb.isoformat(),
            older_mlb.isoformat(),
        ),
    )
    conn.execute("INSERT INTO decisions VALUES (?, ?)", ("dec-mlb", "snap-mlb"))
    oldest = _oldest_unsettled_start(conn, now)
    assert oldest == tip
    windows = _result_windows(oldest, now, _DEFAULT_LOOKBACK_DAYS)
    assert any(days > _DEFAULT_LOOKBACK_DAYS for _end, days in windows)


def test_link_methods_links_lowercase_nba_older_than_lookback(tmp_path):
    now = datetime(2026, 11, 20, 15, tzinfo=UTC)
    captured = (now - timedelta(days=10)).isoformat()
    assert now - timedelta(days=10) < now - timedelta(days=_DEFAULT_LOOKBACK_DAYS)
    db = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE market_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                sport TEXT NOT NULL,
                event_id TEXT NOT NULL,
                outcome_id TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
            ("snap-nba", "nba", "e-nba", "o-nba", captured, captured),
        )
        conn.execute(
            "INSERT INTO market_snapshots VALUES (?, ?, ?, ?, ?, ?)",
            ("snap-mlb", "MLB", "e-mlb", "o-mlb", captured, captured),
        )
    link_methods(
        db,
        [
            {"outcome_id": "o-nba", "event_id": "e-nba", "as_of": captured},
            {"outcome_id": "o-mlb", "event_id": "e-mlb", "as_of": captured},
        ],
        {"o-nba": {"power": 0.55}, "o-mlb": {"power": 0.4}},
    )
    with sqlite3.connect(db) as conn:
        linked = conn.execute(
            "SELECT snapshot_id, method, prob FROM nba_consensus_methods ORDER BY snapshot_id"
        ).fetchall()
    assert linked == [("snap-nba", "power", 0.55)]
