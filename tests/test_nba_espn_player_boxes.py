"""ESPN player box scores: parse, cache, store (offline).

The team-level store keeps only the team line. This one keeps every player's line, including
the players who did not play, so a later backtest can see who was missing from each game.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from outlier_nba.ingest import espn, espn_players as ep

FIX = Path(__file__).parent / "fixtures" / "nba"


def _payload() -> dict:
    return json.loads((FIX / "espn_playerbox_401909452.json").read_text(encoding="utf-8"))


def _by_name(rows: list[ep.PlayerBox]) -> dict[str, ep.PlayerBox]:
    return {r.name: r for r in rows}


class _NoSleep(espn.Throttle):
    def __init__(self) -> None:
        super().__init__(sleep=lambda _s: None)


# --- parsing ------------------------------------------------------------------------


def test_every_listed_player_becomes_a_row_with_a_resolved_team():
    rows = ep.parse_player_boxes(_payload())

    assert len(rows) == 13
    assert {r.team for r in rows} == {"BOS", "DET"}
    assert {r.game_id for r in rows} == {"401909452"}


def test_a_player_who_played_carries_minutes_counting_stats_and_split_shooting():
    tatum = _by_name(ep.parse_player_boxes(_payload()))["Jayson Tatum"]

    assert (tatum.played, tatum.starter) == (True, True)
    assert tatum.minutes == 37 and tatum.pts == 27
    assert tatum.fga >= tatum.fgm >= 0 and tatum.fta >= tatum.ftm >= 0
    assert tatum.athlete_id.isdigit()


def test_a_player_who_did_not_play_is_kept_with_no_stats():
    conley = _by_name(ep.parse_player_boxes(_payload()))["Mike Conley"]

    assert conley.played is False
    assert conley.minutes is None and conley.pts is None
    assert conley.reason  # ESPN's reason text is stored as given


def test_a_payload_without_player_boxes_gives_no_rows():
    assert ep.parse_player_boxes({"header": {"id": "1"}, "boxscore": {"teams": []}}) == []
    assert ep.parse_player_boxes({}) == []


def test_an_unresolvable_team_is_skipped_not_guessed():
    payload = _payload()
    payload["boxscore"]["players"][0]["team"]["abbreviation"] = "ZZZ"

    rows = ep.parse_player_boxes(payload)

    assert {r.team for r in rows} == {"DET"}


# --- cache --------------------------------------------------------------------------


def test_cache_keeps_only_the_player_boxes_and_returns_them(tmp_path):
    cache = espn.EspnCache(tmp_path)
    payload = _payload()
    payload["plays"] = [{"id": i} for i in range(500)]  # ~500 plays per game: never stored

    cache.put_player_box("401909452", payload)
    stored = cache.get_player_box("401909452")

    assert stored is not None and "plays" not in stored
    assert len(ep.parse_player_boxes(stored)) == 13
    assert cache.player_box_ids() == {"401909452"}


def test_a_missing_or_corrupt_cache_entry_is_a_miss(tmp_path):
    cache = espn.EspnCache(tmp_path)
    assert cache.get_player_box("1") is None
    (tmp_path / "playerbox").mkdir()
    (tmp_path / "playerbox" / "2.json.gz").write_bytes(b"not gzip")
    assert cache.get_player_box("2") is None


# --- fetching -----------------------------------------------------------------------


def test_fetch_skips_cached_games_and_stores_the_rest(tmp_path):
    cache = espn.EspnCache(tmp_path)
    cache.put_player_box("A", _payload())
    seen: list[str] = []

    def fetch(url: str) -> dict:
        seen.append(url)
        return _payload()

    made = ep.fetch_player_boxes(["A", "B"], cache, fetch, _NoSleep())

    assert made == 1 and len(seen) == 1 and seen[0].endswith("summary?event=B")
    assert cache.player_box_ids() == {"A", "B"}


def test_a_404_is_cached_as_no_box_score_and_not_retried(tmp_path):
    cache = espn.EspnCache(tmp_path)
    calls = {"n": 0}

    def fetch(url: str) -> dict:
        calls["n"] += 1
        raise espn.NotFoundError("404")

    ep.fetch_player_boxes(["X"], cache, fetch, _NoSleep())
    ep.fetch_player_boxes(["X"], cache, fetch, _NoSleep())

    assert calls["n"] == 1 and ep.parse_player_boxes(cache.get_player_box("X") or {}) == []


def test_a_block_stops_the_run_instead_of_hammering(tmp_path):
    def fetch(url: str) -> dict:
        raise espn.BlockedError("403")

    with pytest.raises(espn.BlockedError):
        ep.fetch_player_boxes(["A", "B"], espn.EspnCache(tmp_path), fetch, _NoSleep())


def _scoreboard(game_id: str, home: str, away: str, season_year: int = 2027) -> dict:
    def side(where: str, abbr: str, score: str) -> dict:
        return {"homeAway": where, "score": score, "team": {"abbreviation": abbr}}

    return {
        "events": [
            {
                "id": game_id,
                "date": "2026-12-05T00:30Z",
                "season": {"year": season_year, "type": 2},
                "competitions": [
                    {
                        "status": {"type": {"name": "STATUS_FINAL"}},
                        "competitors": [side("home", home, "110"), side("away", away, "100")],
                    }
                ],
            }
        ]
    }


def test_pending_ids_are_final_games_without_a_player_box(tmp_path):
    cache = espn.EspnCache(tmp_path)
    cache.put_scoreboard("20261204", _scoreboard("G1", "DET", "BOS"))
    cache.put_scoreboard("20261205", _scoreboard("G2", "POR", "MEM"))
    cache.put_player_box("G1", _payload())

    assert ep.pending_player_box_ids(cache) == ["G2"]
    assert ep.pending_player_box_ids(cache, season="2025-26") == []


# --- store --------------------------------------------------------------------------


def _built(tmp_path) -> tuple[espn.EspnCache, Path]:
    cache = espn.EspnCache(tmp_path / "cache")
    cache.put_scoreboard("20261205", _scoreboard("401909452", "DET", "BOS"))
    cache.put_player_box("401909452", _payload())
    return cache, tmp_path / "boxes.sqlite3"


def test_store_holds_one_row_per_player_with_the_game_attached(tmp_path):
    cache, db = _built(tmp_path)

    counts = ep.build_player_store(cache, db)

    assert counts == {"games": 1, "players": 13}
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT season, home, away, team, minutes FROM player_games WHERE name='Jayson Tatum'"
        ).fetchone()
    finally:
        conn.close()
    assert row == ("2026-27", "DET", "BOS", "BOS", 37)


def test_rebuilding_is_idempotent_and_adds_new_games(tmp_path):
    cache, db = _built(tmp_path)
    ep.build_player_store(cache, db)
    ep.build_player_store(cache, db)
    assert ep.store_counts(db) == {"games": 1, "players": 13}

    cache.put_scoreboard("20261206", _scoreboard("G9", "POR", "MEM"))
    cache.put_player_box("G9", _payload() | {"header": {"id": "G9"}})
    ep.build_player_store(cache, db)

    assert ep.store_counts(db) == {"games": 2, "players": 26}


def test_did_not_play_rows_are_queryable_by_team_and_season(tmp_path):
    cache, db = _built(tmp_path)
    ep.build_player_store(cache, db)

    out = ep.did_not_play(db, team="BOS", season="2026-27")

    assert {r["name"] for r in out} == {"Chris Cenac Jr.", "Mike Conley"}
    assert ep.did_not_play(db, team="DET", season="2025-26") == []


def test_a_game_with_an_empty_box_adds_no_rows_but_is_reported(tmp_path):
    cache = espn.EspnCache(tmp_path / "cache")
    cache.put_scoreboard("20261205", _scoreboard("G1", "DET", "BOS"))
    cache.put_player_box("G1", {})
    db = tmp_path / "boxes.sqlite3"

    counts = ep.build_player_store(cache, db)

    assert counts == {"games": 0, "players": 0}
    assert ep.missing_boxes(cache) == ["G1"]


# --- CLI ----------------------------------------------------------------------------


def test_cli_fetches_pending_boxes_and_builds_the_store(tmp_path, monkeypatch, capsys):
    from outlier_nba import cli

    cache = espn.EspnCache(tmp_path / "cache")
    cache.put_scoreboard("20261205", _scoreboard("401909452", "DET", "BOS"))
    monkeypatch.setattr(espn, "http_fetch", lambda url: _payload())
    monkeypatch.setattr(espn.Throttle, "wait", lambda self: None)
    db = tmp_path / "boxes.sqlite3"

    code = cli.main(
        ["player-boxes", "--season", "2026-27", "--cache-dir", str(tmp_path / "cache"),
         "--db", str(db)]
    )  # fmt: skip

    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["requested"] == 1 and out["store"] == {"games": 1, "players": 13}
    assert out["empty_boxes"] == []


def test_cli_stops_cleanly_when_espn_blocks(tmp_path, monkeypatch, capsys):
    from outlier_nba import cli

    cache = espn.EspnCache(tmp_path / "cache")
    cache.put_scoreboard("20261205", _scoreboard("G1", "DET", "BOS"))

    def blocked(url: str) -> dict:
        raise espn.BlockedError("403")

    monkeypatch.setattr(espn, "http_fetch", blocked)
    monkeypatch.setattr(espn.Throttle, "wait", lambda self: None)

    code = cli.main(
        ["player-boxes", "--cache-dir", str(tmp_path / "cache"), "--db", str(tmp_path / "b.db")]
    )

    assert code == 4 and "blocked" in capsys.readouterr().out
