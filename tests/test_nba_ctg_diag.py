"""Diagnostic CTG columns in team_ratings: blank without data, as-of guarded, never a model input."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from outlier_nba import team_run
from outlier_nba.ctg_diag import CTG_DIAG_FIELDS, ctg_diag_rows
from outlier_nba.ingest import ctg
from outlier_nba.ratings.model import TeamParams
from tests.nba_synth import synth_history

FIX = Path(__file__).parent / "fixtures" / "ctg"
PARAMS = TeamParams(lam=20.0, tau=1e6, carry=0.5)
SLATE = "2026-10-21"
BEFORE = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)  # the evening before the slate day
ON_DAY = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)  # after the slate's Eastern midnight


@pytest.fixture(scope="module")
def state():
    return team_run.compute_team_state(synth_history(), SLATE, PARAMS, "given")


def _store(tmp_path: Path, file: str, as_of: datetime) -> Path:
    path = tmp_path / "ctg.sqlite3"
    conn = sqlite3.connect(path)
    ctg.ensure_schema(conn)
    table = ctg.read_season_table(FIX / file)
    ctg.import_season_table(conn, table, season="2026-27", as_of_utc=as_of)
    conn.close()
    return path


def _by_team(rows):
    return {r["team"]: r for r in rows}


def test_no_store_gives_blank_columns_and_the_same_fields_otherwise(state, tmp_path) -> None:
    rows = team_run.ratings_rows(state, ctg_store=tmp_path / "absent.sqlite3")
    base = ["team", "off_per100", "def_per100", "net_per100", "pace_effect", "elo"]
    assert list(rows[0]) == [*base, *CTG_DIAG_FIELDS]
    assert len(rows) == 30
    assert all(r[f] == "" for r in rows for f in CTG_DIAG_FIELDS)


def test_summary_capture_before_the_slate_fills_the_columns(state, tmp_path) -> None:
    store = _store(tmp_path, "summary_synthetic.csv", BEFORE)
    bos = _by_team(team_run.ratings_rows(state, ctg_store=store))["BOS"]
    assert bos["ctg_net_raw"] == 6.0  # 114 - 108
    assert bos["ctg_l2w_net_raw"] == 5.0  # 113 - 108
    assert bos["ctg_gp"] == 20 and bos["ctg_asof"].startswith("2026-10-20T12:00:00")


def test_a_capture_taken_on_the_slate_day_stays_blank(state, tmp_path) -> None:
    store = _store(tmp_path, "summary_synthetic.csv", ON_DAY)
    rows = team_run.ratings_rows(state, ctg_store=store)
    assert all(r[f] == "" for r in rows for f in CTG_DIAG_FIELDS)


def test_fourfactors_alone_gives_net_and_games_but_no_l2w(state, tmp_path) -> None:
    store = _store(tmp_path, "fourfactors_synthetic.csv", BEFORE)
    got = ctg_diag_rows(store, "2026-27", SLATE)
    assert got and all(r["ctg_l2w_net_raw"] == "" for r in got.values())
    assert any(r["ctg_net_raw"] != "" and r["ctg_gp"] != "" for r in got.values())


def test_an_unreadable_store_is_blank_not_an_error(state, tmp_path) -> None:
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"this is not a sqlite database")
    rows = team_run.ratings_rows(state, ctg_store=bad)
    assert all(r[f] == "" for r in rows for f in CTG_DIAG_FIELDS)


def test_a_game_log_only_store_is_blank(state, tmp_path) -> None:
    path = tmp_path / "ctg.sqlite3"
    conn = sqlite3.connect(path)
    ctg.ensure_schema(conn)
    ctg.import_gamelog(
        conn, ctg.read_gamelog(FIX / "gamelog_new_synthetic.json", team="BOS"),
        file_sha256="a" * 64, as_of_utc=BEFORE,
    )  # fmt: skip
    conn.close()
    rows = team_run.ratings_rows(state, ctg_store=path)
    assert all(r[f] == "" for r in rows for f in CTG_DIAG_FIELDS)


def test_the_diagnostics_never_change_a_model_column(state, tmp_path) -> None:
    store = _store(tmp_path, "summary_synthetic.csv", BEFORE)
    model = ["team", "off_per100", "def_per100", "net_per100", "pace_effect", "elo"]
    with_ctg = [{k: r[k] for k in model} for r in team_run.ratings_rows(state, ctg_store=store)]
    without = [
        {k: r[k] for k in model}
        for r in team_run.ratings_rows(state, ctg_store=tmp_path / "absent.sqlite3")
    ]
    assert with_ctg == without
