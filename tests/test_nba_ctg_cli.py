"""``ctg-import`` and ``backtest --ctg-store`` (offline: synthetic fixtures, tmp stores)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from outlier_nba import cli, ctg_cli, team_run
from outlier_nba.ingest import ctg
from outlier_nba.ingest.espn import GameRow

FIX = Path(__file__).parent / "fixtures" / "ctg"
AS_OF = "2026-11-10T12:00:00+00:00"


def _import(tmp_path: Path, *extra: str, file: str = "fourfactors_synthetic.csv") -> list[str]:
    return [
        "ctg-import", str(FIX / file), "--season", "2026-27", "--as-of", AS_OF,
        "--store", str(tmp_path / "ctg.sqlite3"), *extra,
    ]  # fmt: skip


def test_import_season_table_then_again_is_idempotent(tmp_path, capsys) -> None:
    assert cli.main(_import(tmp_path)) == 0
    first = capsys.readouterr().out
    assert "imported" in first and "already_imported" not in first
    assert cli.main(_import(tmp_path)) == 0
    assert "already_imported" in capsys.readouterr().out
    conn = sqlite3.connect(tmp_path / "ctg.sqlite3")
    assert conn.execute("SELECT COUNT(*) FROM ctg_capture").fetchone()[0] == 1


def test_import_prints_the_as_of_it_will_use(tmp_path, capsys) -> None:
    assert cli.main(_import(tmp_path)) == 0
    assert "2026-11-10T12:00:00" in capsys.readouterr().out


def test_import_game_log_with_team_stores_games(tmp_path, capsys) -> None:
    args = _import(tmp_path, "--team", "BOS", file="gamelog_new_synthetic.json")
    assert cli.main(args) == 0
    conn = sqlite3.connect(tmp_path / "ctg.sqlite3")
    ctg.ensure_schema(conn)
    assert {g.team for g in ctg.load_team_games(conn)} == {"BOS"}


def test_import_bad_header_exits_4(tmp_path, capsys) -> None:
    bad = tmp_path / "bad.csv"
    bad.write_text("Team,Foo\nBoston,1\n", encoding="utf-8")
    code = cli.main(
        ["ctg-import", str(bad), "--season", "2026-27", "--store", str(tmp_path / "s.sqlite3")]
    )
    assert code == 4
    assert "unrecognised CTG table" in capsys.readouterr().out


def test_import_mislabeled_game_log_exits_4(tmp_path, capsys) -> None:
    args = _import(tmp_path, "--team", "BOS", file="gamelog_mislabeled.json")
    assert cli.main(args) == 4


def test_import_future_as_of_exits_4(tmp_path) -> None:
    args = _import(tmp_path)
    args[args.index("--as-of") + 1] = "2999-01-01T00:00:00+00:00"
    assert cli.main(args) == 4


def test_import_naive_as_of_exits_4(tmp_path) -> None:
    args = _import(tmp_path)
    args[args.index("--as-of") + 1] = "2026-11-10T12:00:00"
    assert cli.main(args) == 4


def test_import_refuses_a_store_inside_the_repo(capsys) -> None:
    inside = Path(ctg_cli.__file__).resolve().parents[1] / "ctg_should_not_exist.sqlite3"
    code = cli.main(
        ["ctg-import", str(FIX / "fourfactors_synthetic.csv"), "--season", "2026-27",
         "--as-of", AS_OF, "--store", str(inside)]
    )  # fmt: skip
    assert code == 2 and not inside.exists()


def test_import_missing_file_exits_2(tmp_path) -> None:
    code = cli.main(
        ["ctg-import", str(tmp_path / "nope.csv"), "--season", "2026-27", "--as-of", AS_OF,
         "--store", str(tmp_path / "s.sqlite3")]
    )  # fmt: skip
    assert code == 2


# ----------------------------------------------------------------------------- backtest side


def _espn(gid: str, day: int, home: str, away: str, hp: int, ap: int) -> GameRow:
    return GameRow(
        game_id=gid, season="2026-27", season_type=2,
        start_utc=datetime(2026, 11, day, 0, 30, tzinfo=UTC), home=home, away=away,
        home_pts=hp, away_pts=ap, periods=4, ot_periods=0, neutral=False, attendance=1, note="",
    )  # fmt: skip


def _ctg_game(day: int, team: str, opp: str, tp: int, op: int) -> ctg.CTGGame:
    return ctg.CTGGame(
        season="2026-27", season_type="regular", game_date=date(2026, 11, day), team=team,
        opp=opp, venue=None, team_pts=tp, opp_pts=op, off_pp100=115.0, def_pp100=104.0,
        metrics={},
    )  # fmt: skip


def _store_with(tmp_path: Path, games: list[ctg.CTGGame]) -> Path:
    path = tmp_path / "ctg.sqlite3"
    conn = sqlite3.connect(path)
    ctg.ensure_schema(conn)
    ctg.import_gamelog(
        conn, games, file_sha256="a" * 64, as_of_utc=datetime(2026, 11, 10, tzinfo=UTC)
    )
    conn.close()
    return path


GAMES = [_espn("e1", 4, "BOS", "NYK", 110, 100), _espn("e2", 6, "BOS", "MIA", 105, 99)]


def test_alt_eff_from_store_joins_and_reports(tmp_path) -> None:
    store = _store_with(
        tmp_path, [_ctg_game(3, "BOS", "NYK", 110, 100), _ctg_game(5, "BOS", "MIA", 105, 99)]
    )
    alt, report, code = ctg_cli.alt_eff_from_store(
        store, GAMES, ["2026-27"], min_season_games=2, allow_partial=False
    )
    assert code is None and set(alt or {}) == {"e1", "e2"}
    assert report["matched_by_season"] == {"2026-27": 2}
    assert report["coverage_problems"] == [] and report["flagged_teams"] == []


def test_thin_coverage_fails_with_exit_6_unless_partial_is_allowed(tmp_path, capsys) -> None:
    store = _store_with(tmp_path, [_ctg_game(3, "BOS", "NYK", 110, 100)])
    alt, _, code = ctg_cli.alt_eff_from_store(
        store, GAMES, ["2026-27"], min_season_games=2, allow_partial=False
    )
    assert alt is None and code == 6
    assert "2026-27" in capsys.readouterr().out
    alt, report, code = ctg_cli.alt_eff_from_store(
        store, GAMES, ["2026-27"], min_season_games=2, allow_partial=True
    )
    assert code is None and set(alt or {}) == {"e1"} and report["coverage_problems"]


def test_nothing_matched_is_exit_6_even_when_partial_is_allowed(tmp_path) -> None:
    store = _store_with(tmp_path, [_ctg_game(3, "BOS", "CHI", 90, 80)])
    alt, _, code = ctg_cli.alt_eff_from_store(
        store, GAMES, ["2026-27"], min_season_games=1, allow_partial=True
    )
    assert alt is None and code == 6


def test_missing_ctg_store_exits_2(tmp_path) -> None:
    _, _, code = ctg_cli.alt_eff_from_store(
        tmp_path / "absent.sqlite3", GAMES, ["2026-27"], min_season_games=1, allow_partial=False
    )
    assert code == 2


def test_backtest_command_passes_alt_eff_to_run_backtest(tmp_path, monkeypatch) -> None:
    from outlier_nba.track import backtest

    store = _store_with(
        tmp_path, [_ctg_game(3, "BOS", "NYK", 110, 100), _ctg_game(5, "BOS", "MIA", 105, 99)]
    )

    class Reached(Exception):
        pass

    def fake_run(games, **kw):
        raise Reached(kw["alt_eff"])

    monkeypatch.setattr(team_run, "load_store_games", lambda _p: GAMES)
    monkeypatch.setattr(backtest, "run_backtest", fake_run)
    with pytest.raises(Reached) as seen:
        cli.main(
            ["backtest", "--seasons", "2026-27", "--tune-season", "2025-26", "--no-tune",
             "--ctg-store", str(store), "--min-season-games", "2",
             "--store", str(tmp_path / "games.sqlite3")]
        )  # fmt: skip
    assert set(seen.value.args[0]) == {"e1", "e2"}


def test_backtest_command_stops_with_6_on_thin_ctg_coverage(tmp_path, monkeypatch) -> None:
    store = _store_with(tmp_path, [_ctg_game(3, "BOS", "NYK", 110, 100)])
    monkeypatch.setattr(team_run, "load_store_games", lambda _p: GAMES)
    code = cli.main(
        ["backtest", "--seasons", "2026-27", "--tune-season", "2025-26", "--no-tune",
         "--ctg-store", str(store), "--min-season-games", "2",
         "--store", str(tmp_path / "games.sqlite3")]
    )  # fmt: skip
    assert code == 6
