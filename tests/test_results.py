from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from outlier_scrapers import feedback, results


NOW = datetime(2026, 8, 8, 12, tzinfo=timezone.utc)


def _scoreboard(*, completed: bool = True) -> dict:
    return {
        "events": [
            {
                "id": "espn-1",
                "status": {"type": {"completed": completed}},
                "competitions": [
                    {
                        "id": "espn-1",
                        "competitors": [
                            {
                                "homeAway": "away",
                                "score": "91",
                                "team": {"abbreviation": "ATL"},
                            },
                            {
                                "homeAway": "home",
                                "score": "87",
                                "team": {"abbreviation": "WSH"},
                            },
                        ],
                    }
                ],
            }
        ]
    }


def _summary() -> dict:
    return {
        "boxscore": {
            "players": [
                {
                    "statistics": [
                        {
                            "name": "statistics",
                            "labels": ["MIN", "FG", "3PT", "REB", "AST", "PTS"],
                            "athletes": [
                                {
                                    "athlete": {"displayName": "Allisha Gray"},
                                    "stats": ["34", "7-15", "2-5", "4", "3", "20"],
                                }
                            ],
                        }
                    ]
                }
            ]
        }
    }


def _seed(conn: sqlite3.Connection, suffix: str, selection: str, market_type: str, line: str):
    snapshot_id = f"snapshot-{suffix}"
    decision_id = f"decision-{suffix}"
    conn.execute(
        """
        INSERT INTO market_snapshots (
            snapshot_id, captured_at, sport, event_id, market_id, outcome_id,
            selection, line, price, book, market_type, event_starts_at, created_at
        ) VALUES (?, ?, 'WNBA', 'outlier-event', ?, ?, ?, ?, -110, 'Book', ?, ?, ?)
        """,
        (
            snapshot_id,
            "2026-08-07T20:00:00+00:00",
            f"market-{suffix}",
            f"outcome-{suffix}",
            selection,
            line,
            market_type,
            "2026-08-07T23:30:00+00:00",
            "2026-08-07T20:00:00+00:00",
        ),
    )
    conn.execute(
        """
        INSERT INTO decisions (
            decision_id, snapshot_id, pipeline_verdict, final_verdict, units,
            created_at, updated_at
        ) VALUES (?, ?, 'PLAY', 'PLAY', 1, ?, ?)
        """,
        (decision_id, snapshot_id, NOW.isoformat(), NOW.isoformat()),
    )


def test_collects_final_game_and_player_results_with_strict_matching(tmp_path):
    db = tmp_path / "feedback.sqlite3"
    feedback.initialize_database(db)
    with feedback.open_database(db) as conn:
        _seed(conn, "total", "ATL @ WAS Total O/U OVER 175.5", "GAMELINE", "175.5")
        _seed(conn, "player", "Allisha Gray - Points OVER 18.5", "PLAYER_PROP", "18.5")

        def fake_fetch(url: str) -> dict:
            return _summary() if "/summary?" in url else _scoreboard()

        rows, summary = results.collect_settlement_rows(
            conn, ["WNBA"], lookback_days=3, now=NOW, fetch_json=fake_fetch
        )

    assert summary["settlement_rows"] == 2
    by_market = {row["market_id"]: row for row in rows}
    assert by_market["market-total"]["actual_result"] == "178"
    assert by_market["market-total"]["win_loss_push"] == "W"
    assert by_market["market-player"]["actual_result"] == "20"
    assert by_market["market-player"]["win_loss_push"] == "W"
    # Only one snapshot was ever captured for this outcome, so there is no
    # genuine close distinct from the take: reporting -110 here would be the
    # historical zero-CLV bug (the take silently standing in as its own
    # close). No line-movement export exists in this test, so it stays
    # unknown rather than a manufactured number.
    assert by_market["market-player"]["closing_price"] is None
    assert by_market["market-total"]["closing_price"] is None


def test_distinct_second_snapshot_is_used_as_the_close(tmp_path):
    db = tmp_path / "feedback.sqlite3"
    feedback.initialize_database(db)
    with feedback.open_database(db) as conn:
        _seed(conn, "player", "Allisha Gray - Points OVER 18.5", "PLAYER_PROP", "18.5")
        # A later, distinct capture of the same outcome/book closer to game
        # time is a genuine close and should be preferred over "unknown".
        conn.execute(
            """
            INSERT INTO market_snapshots (
                snapshot_id, captured_at, sport, event_id, market_id, outcome_id,
                selection, line, price, book, market_type, event_starts_at, created_at
            ) VALUES (
                'snapshot-player-close', '2026-08-07T23:00:00+00:00', 'WNBA',
                'outlier-event', 'market-player', 'outcome-player',
                'Allisha Gray - Points OVER 18.5', '19.5', -120, 'Book',
                'PLAYER_PROP', '2026-08-07T23:30:00+00:00', '2026-08-07T23:00:00+00:00'
            )
            """
        )

        def fake_fetch(url: str) -> dict:
            return _summary() if "/summary?" in url else _scoreboard()

        rows, _summary_stats = results.collect_settlement_rows(
            conn, ["WNBA"], lookback_days=3, now=NOW, fetch_json=fake_fetch
        )

    row = rows[0]
    assert row["closing_line"] == "19.5"
    assert row["closing_price"] == -120


def test_nonfinal_events_are_never_graded(tmp_path):
    db = tmp_path / "feedback.sqlite3"
    feedback.initialize_database(db)
    with feedback.open_database(db) as conn:
        _seed(conn, "spread", "ATL @ WAS Spread AWAY -5.5", "GAMELINE", "-5.5")
        rows, summary = results.collect_settlement_rows(
            conn,
            ["WNBA"],
            lookback_days=3,
            now=NOW,
            fetch_json=lambda _url: _scoreboard(completed=False),
        )

    assert rows == []
    assert summary["provider_event_count"] == 0
    assert summary["unmatched_event_count"] == 1


def test_spread_and_push_grading():
    event = results.FinalEvent(
        provider_event_id="1",
        sport="WNBA",
        event_date=NOW.date(),
        away="ATL",
        home="WSH",
        away_score=91,
        home_score=87,
        players={},
    )
    assert results._grade_row(
        {"selection": "ATL @ WAS Spread AWAY -4", "line": "-4", "market_type": "GAMELINE"},
        event,
    ) == (4, "PUSH")
    assert results._grade_row(
        {"selection": "ATL @ WAS Point Spread AWAY -4", "line": "-4", "market_type": "GAMELINE"},
        event,
    ) == (4, "PUSH")
    assert results._grade_row(
        {"selection": "ATL @ WAS Money Line HOME 0", "line": "0", "market_type": "GAMELINE"},
        event,
    ) == (-4, "L")
    assert results._grade_row(
        {"selection": "ATL @ WAS ML AWAY 0", "line": "0", "market_type": "GAMELINE"},
        event,
    ) == (4, "W")
    assert results._grade_row(
        {"selection": "ATL @ WAS Moneyline HOME 0", "line": "0", "market_type": "GAMELINE"},
        event,
    ) == (-4, "L")
    assert results._grade_row(
        {"selection": "ATL @ WAS ML_3WAY AWAY 0", "line": "0", "market_type": "GAMELINE"},
        event,
    ) == (4, "W")
    assert results._grade_row(
        {"selection": "ATL @ WAS Moneyline Three Way HOME 0", "line": "0", "market_type": "GAMELINE"},
        event,
    ) == (-4, "L")
    assert results._grade_row(
        {"selection": "ATL @ WAS Total Three Way UNDER 178", "line": "178", "market_type": "GAMELINE"},
        event,
    ) == (178, "L")
    assert results._grade_row(
        {"selection": "ATL @ WAS Total Three Way OVER 177.5", "line": "177.5", "market_type": "GAMELINE"},
        event,
    ) == (178, "W")
    assert results._grade_row(
        {"selection": "ATL @ WAS Total O/U UNDER 180.5", "line": "180.5", "market_type": "GAMELINE"},
        event,
    ) == (178, "W")


def test_wnba_compact_alt_spread_grades_win_loss_and_integer_push():
    """WNBA alt spreads are stored as "TEAM ±line", not a full gameline selection.

    Away ATL 91, home WSH 87. ATL -3 covers, ATL -5 does not, and WAS +4
    (Outlier's Mystics code; ESPN says WSH) lands on the number and pushes.
    A team that did not play, or a selection whose sign disagrees with the
    row line, stays ungraded.
    """
    event = results.FinalEvent(
        provider_event_id="1",
        sport="WNBA",
        event_date=NOW.date(),
        away="ATL",
        home="WSH",
        away_score=91,
        home_score=87,
        players={},
    )
    assert results._grade_row(
        {"selection": "ATL -3", "line": "-3", "market_type": "GAMELINE"},
        event,
    ) == (4, "W")
    assert results._grade_row(
        {"selection": "ATL -5", "line": "-5", "market_type": "GAMELINE"},
        event,
    ) == (4, "L")
    assert results._grade_row(
        {"selection": "WAS +4", "line": "4", "market_type": "GAMELINE"},
        event,
    ) == (-4, "PUSH")
    assert (
        results._grade_row(
            {"selection": "NYL +4", "line": "4", "market_type": "GAMELINE"},
            event,
        )
        is None
    )
    assert (
        results._grade_row(
            {"selection": "ATL +4", "line": "-4", "market_type": "GAMELINE"},
            event,
        )
        is None
    )


def test_wnba_compact_alt_spread_settles_instead_of_staying_unsupported(tmp_path):
    """The collector must attach the final and grade the compact selection.

    Without a matchup in the selection these rows never reach a W/L/P, so the
    ledger keeps them unsettled.
    """
    db = tmp_path / "feedback.sqlite3"
    feedback.initialize_database(db)
    with feedback.open_database(db) as conn:
        _seed(conn, "alt-win", "ATL -3", "GAMELINE", "-3")
        _seed(conn, "alt-loss", "ATL -5", "GAMELINE", "-5")
        _seed(conn, "alt-push", "WAS +4", "GAMELINE", "4")
        rows, summary = results.collect_settlement_rows(
            conn,
            ["WNBA"],
            lookback_days=3,
            now=NOW,
            fetch_json=lambda _url: _scoreboard(),
        )

    by_market = {row["market_id"]: row for row in rows}
    assert summary["unsupported_count"] == 0
    assert summary["unmatched_event_count"] == 0
    assert summary["settlement_rows"] == 3
    assert by_market["market-alt-win"]["win_loss_push"] == "W"
    assert by_market["market-alt-win"]["actual_result"] == "4"
    assert by_market["market-alt-loss"]["win_loss_push"] == "L"
    assert by_market["market-alt-push"]["win_loss_push"] == "PUSH"
    assert by_market["market-alt-push"]["actual_result"] == "-4"


def test_three_way_gamelines_lose_on_a_draw_instead_of_pushing():
    """Three-way markets carry a third outcome, so a tie is a loss, not a push.

    ``normalizer.game_sides("MONEYLINE_THREE_WAY")`` is ``(HOME, AWAY, DRAW)``
    and ``pack_market.NO_PUSH_MARKETS`` lists ``ML_3WAY``: a draw settles the
    DRAW side, so HOME and AWAY both lose and the stake is not returned.
    Grading one as PUSH drops a real loss out of the hit-rate and calibration
    fit in ``calibration.py``, which only keeps W/L rows.
    """
    tied = results.FinalEvent(
        provider_event_id="1",
        sport="WNBA",
        event_date=NOW.date(),
        away="ATL",
        home="WSH",
        away_score=20,
        home_score=20,
        players={},
    )
    for selection in (
        "ATL @ WAS ML_3WAY HOME 0",
        "ATL @ WAS ML_3WAY AWAY 0",
        "ATL @ WAS Moneyline Three Way HOME 0",
        "ATL @ WAS Moneyline 3-Way AWAY 0",
    ):
        assert results._grade_row(
            {"selection": selection, "line": "0", "market_type": "GAMELINE"}, tied
        ) == (0, "L"), selection

    # A two-way moneyline has no third outcome, so a tie still pushes.
    for selection in ("ATL @ WAS Money Line HOME 0", "ATL @ WAS ML AWAY 0"):
        assert results._grade_row(
            {"selection": selection, "line": "0", "market_type": "GAMELINE"}, tied
        ) == (0, "PUSH"), selection


def test_three_way_total_landing_on_the_number_loses_both_sides():
    event = results.FinalEvent(
        provider_event_id="2",
        sport="WNBA",
        event_date=NOW.date(),
        away="ATL",
        home="WSH",
        away_score=91,
        home_score=87,
        players={},
    )
    for selection in (
        "ATL @ WAS Total Three Way OVER 178",
        "ATL @ WAS Total Three Way UNDER 178",
        "ATL @ WAS Total 3-Way OVER 178",
        "ATL @ WAS Total 3 Way UNDER 178",
    ):
        assert results._grade_row(
            {"selection": selection, "line": "178", "market_type": "GAMELINE"}, event
        ) == (178, "L"), selection


def test_game_total_grading_rejects_unknown_scope_and_embedded_patterns():
    event = results.FinalEvent(
        provider_event_id="3",
        sport="WNBA",
        event_date=NOW.date(),
        away="ATL",
        home="WSH",
        away_score=91,
        home_score=87,
        players={},
    )
    for selection in (
        "ATL @ WAS 1H Total O/U OVER 178.5",
        "ATL @ WAS Unknown Period Total O/U OVER 178.5",
        "commentary Total O/U OVER 178.5 ATL @ WAS",
        "ATL @ WAS Team Total OVER 91.5",
        "ATL @ WAS WSH Team Total OVER 87.5",
        "ATL @ WAS 1st Half Total OVER 90.5",
        "ATL @ WAS 1H Spread HOME -2",
        "ATL @ WAS 1st Half Moneyline HOME 0",
    ):
        assert results._grade_row(
            {"selection": selection, "line": "178.5", "market_type": "GAMELINE"}, event
        ) is None, selection

    assert results._grade_row(
        {"selection": "ATL @ WAS Total O/U OVER 178.5", "line": "178.5", "market_type": "GAMELINE"},
        event,
    ) == (178, "L")

    # A two-way total landing on the number still pushes.
    assert results._grade_row(
        {"selection": "ATL @ WAS Total O/U UNDER 178", "line": "178", "market_type": "GAMELINE"},
        event,
    ) == (178, "PUSH")


def test_team_total_matches_by_exact_team_alias_and_grades():
    event = results.FinalEvent(
        provider_event_id="1",
        sport="WNBA",
        event_date=NOW.date(),
        away="ATL",
        home="WSH",
        away_score=91,
        home_score=87,
        players={},
    )
    assert results._team_total_event_match(event, "WAS Team Total UNDER 87.5")
    assert results._grade_row(
        {
            "selection": "WAS Team Total UNDER 87.5",
            "line": "87.5",
            "market_type": "TEAM_PROP",
        },
        event,
    ) == (87, "W")


def test_mlb_whitelist_stat_derivations():
    stats = {
        "BATTING:H": 2,
        "BATTING:R": 1,
        "BATTING:RBI": 3,
        "BATTING:BB": 1,
        "PITCHING:K": 7,
        "PITCHING:ER": 2,
        "PITCHING:OUTS": 18,
    }
    assert results._player_actual("Hits + Runs + RBIs", stats, "MLB") == 6
    assert results._player_actual("Strikeouts", stats, "MLB") == 7
    assert results._player_actual("Batting Walks", stats, "MLB") == 1
    assert results._player_actual("Earned Runs", stats, "MLB") == 2
    assert results._player_actual("Outs", stats, "MLB") == 18
    assert results._player_actual("Walks", stats, "MLB") == 1


def test_wnba_three_pointer_and_double_double_derivations():
    stats = {"PTS": 12, "REB": 10, "AST": 4, "STL": 1, "BLK": 0, "3PT": 2}
    assert results._player_actual("Three Pointers", stats, "WNBA") == 2
    assert results._player_actual("Double Double", stats, "WNBA") == 1


def test_mlb_official_boxscore_exposes_full_whitelist_stats():
    payload = {
        "teams": {
            "away": {
                "players": {
                    "ID1": {
                        "person": {"fullName": "Test Hitter"},
                        "stats": {
                            "batting": {
                                "hits": 2,
                                "runs": 1,
                                "rbi": 3,
                                "baseOnBalls": 1,
                                "doubles": 1,
                                "totalBases": 5,
                            }
                        },
                    },
                    "ID2": {
                        "person": {"fullName": "Test Pitcher"},
                        "stats": {
                            "pitching": {
                                "strikeOuts": 7,
                                "earnedRuns": 2,
                                "inningsPitched": "6.2",
                            }
                        },
                    },
                }
            },
            "home": {"players": {}},
        }
    }
    players = results._mlb_boxscore_players(payload)
    assert players["TESTHITTER"]["BATTING:TB"] == 5
    assert players["TESTHITTER"]["BATTING:2B"] == 1
    assert results._player_actual("Hits + Runs + RBIs", players["TESTHITTER"], "MLB") == 6
    assert players["TESTPITCHER"]["PITCHING:OUTS"] == 20


def test_pdx_aliases_to_portland_for_event_match():
    event = results.FinalEvent(
        provider_event_id="1",
        sport="WNBA",
        event_date=NOW.date(),
        away="POR",
        home="PHX",
        away_score=88,
        home_score=85,
        players={},
    )
    assert results._event_match(event, "PDX @ PHX Spread AWAY +6.5")
    assert results._grade_row(
        {
            "selection": "PDX @ PHX Run Line AWAY +6.5",
            "line": "6.5",
            "market_type": "GAMELINE",
        },
        event,
    ) == (3, "W")


def test_player_last_name_fallback_matches_unique_boxscore_name():
    event = results.FinalEvent(
        provider_event_id="1",
        sport="WNBA",
        event_date=NOW.date(),
        away="CHI",
        home="SEA",
        away_score=82,
        home_score=80,
        players={"KAMILLACARDOSO": {"REB": 12, "AST": 2}},
    )
    hits = results._player_event_candidates([event], "Kamilla Cardoso - Rebounds UNDER 8.5")
    assert hits == [event]
    hits = results._player_event_candidates([event], "K. Cardoso - Rebounds UNDER 8.5")
    assert hits == [event]
    assert results._player_boxscore_key(event, "K. Cardoso - Rebounds UNDER 8.5") == "KAMILLACARDOSO"
    assert results._grade_row(
        {
            "selection": "K. Cardoso - Rebounds UNDER 8.5",
            "line": "8.5",
            "market_type": "REB",
        },
        event,
    ) == (12, "L")


def test_last_name_suffix_does_not_match_longer_name():
    event = results.FinalEvent(
        provider_event_id="1",
        sport="MLB",
        event_date=NOW.date(),
        away="NYY",
        home="TOR",
        away_score=4,
        home_score=3,
        players={"GOLDBERG": {"BATTING:H": 1}},
    )
    assert results._player_boxscore_key(event, "A. Berg - Hits OVER 0.5") is None
    assert results._player_event_candidates([event], "A. Berg - Hits OVER 0.5") == []


def test_nyl_alias_matches_espn_new_york_wnba_event():
    event = results.FinalEvent(
        provider_event_id="401857196",
        sport="WNBA",
        event_date=NOW.date(),
        away="NY",
        home="MIN",
        away_score=93,
        home_score=81,
        players={},
    )
    assert results._event_match(event, "NYL @ MIN Total O/U UNDER 176.5")
    assert results._team_total_event_match(event, "NYL Team Total UNDER 88.5")
    assert results._grade_row(
        {
            "selection": "NYL Team Total OVER 88.5",
            "line": "88.5",
            "market_type": "TEAM_PROP",
        },
        event,
    ) == (93, "W")


def test_matchup_prefixed_team_totals_grade_correctly():
    event = results.FinalEvent(
        provider_event_id="401857195",
        sport="WNBA",
        event_date=NOW.date(),
        away="IND",
        home="TOR",
        away_score=103,
        home_score=85,
        players={},
    )
    assert results._team_total_event_match(
        event, "IND @ TOR Indiana Fever - Points UNDER 100.5"
    )
    assert results._grade_row(
        {
            "selection": "IND @ TOR Indiana Fever - Points UNDER 100.5",
            "line": "100.5",
            "market_type": "PTS",
        },
        event,
    ) == (103, "L")
    assert results._grade_row(
        {
            "selection": "IND @ TOR Toronto Tempo - Points UNDER 86.5",
            "line": "86.5",
            "market_type": "PTS",
        },
        event,
    ) == (85, "W")


def test_atlanta_dream_total_grades_against_atlanta_not_los_angeles():
    """ESPN stores the Sparks as LA, which is a substring of ATLANTADREAM.

    The registry resolves the Dream name to ATL and LA to LAS, so the total
    grades against Atlanta. A name that matches neither side still skips when
    both abbreviations sit inside it.
    """
    event = results.FinalEvent(
        provider_event_id="401857200",
        sport="WNBA",
        event_date=NOW.date(),
        away="LA",
        home="ATL",
        away_score=71,
        home_score=88,
        players={},
    )
    assert results._grade_row(
        {
            "selection": "LA @ ATL Atlanta Dream - Points OVER 84.5",
            "line": "84.5",
            "market_type": "PTS",
        },
        event,
    ) == (88, "W")
    assert (
        results._grade_row(
            {
                "selection": "LA @ ATL LAKERSATLANTA - Points OVER 84.5",
                "line": "84.5",
                "market_type": "PTS",
            },
            event,
        )
        is None
    )


def test_matchup_prefixed_team_total_reaches_the_grader_in_the_collector(tmp_path):
    """The " - " in a matchup team total must not route it to the player-prop lookup.

    collect_settlement_rows() overwrote candidates with _player_event_candidates() for
    every selection containing " - ", so "ATL @ WSH Atlanta Dream - Points OVER 84.5"
    was discarded as unmatched and the matchup team-total grader never ran at all.
    """
    db = tmp_path / "feedback.sqlite3"
    feedback.initialize_database(db)
    with feedback.open_database(db) as conn:
        _seed(
            conn,
            "matchup-tt",
            "ATL @ WSH Atlanta Dream - Points OVER 84.5",
            "TEAM_PROP",
            "84.5",
        )

        def fake_fetch(url: str) -> dict:
            return _summary() if "/summary?" in url else _scoreboard()

        rows, summary = results.collect_settlement_rows(
            conn, ["WNBA"], lookback_days=3, now=NOW, fetch_json=fake_fetch
        )

    assert summary["unmatched_event_count"] == 0
    assert summary["settlement_rows"] == 1
    # ATL is the away side and scored 91, so OVER 84.5 wins.
    assert rows[0]["actual_result"] == "91"
    assert rows[0]["win_loss_push"] == "W"


def test_player_prop_selections_still_route_to_the_player_lookup(tmp_path):
    """The matchup carve-out must not divert ordinary "Player - Market" selections."""
    db = tmp_path / "feedback.sqlite3"
    feedback.initialize_database(db)
    with feedback.open_database(db) as conn:
        _seed(conn, "plyr", "Allisha Gray - Points OVER 18.5", "PLAYER_PROP", "18.5")

        def fake_fetch(url: str) -> dict:
            return _summary() if "/summary?" in url else _scoreboard()

        rows, summary = results.collect_settlement_rows(
            conn, ["WNBA"], lookback_days=3, now=NOW, fetch_json=fake_fetch
        )

    assert summary["settlement_rows"] == 1
    assert rows[0]["actual_result"] == "20"
    assert rows[0]["win_loss_push"] == "W"


NBA_BOX_STATS = {
    # A 31-point / 12-rebound / 11-assist night: DD and TD both true.
    "TRIPLE": {"PTS": 31, "REB": 12, "AST": 11, "STL": 2, "BLK": 1, "3PT": 4, "TO": 3},
    # 10 PTS / 10 REB: a double-double only.
    "DOUBLE": {"PTS": 10, "REB": 10, "AST": 2, "STL": 0, "BLK": 0, "3PT": 0, "TO": 1},
    "QUIET": {"PTS": 9, "REB": 3, "AST": 2, "STL": 1, "BLK": 1, "3PT": 1, "TO": 0},
}


def test_nba_grades_singles_combos_dd_and_td_from_box_score():
    t = NBA_BOX_STATS["TRIPLE"]
    assert results._player_actual("Points", t, "NBA") == 31
    assert results._player_actual("Rebounds", t, "NBA") == 12
    assert results._player_actual("Assists", t, "NBA") == 11
    assert results._player_actual("Three Pointers", t, "NBA") == 4
    assert results._player_actual("3PTS", t, "NBA") == 4
    assert results._player_actual("Points + Rebounds", t, "NBA") == 43
    assert results._player_actual("Points + Assists", t, "NBA") == 42
    assert results._player_actual("Rebounds + Assists", t, "NBA") == 23
    assert results._player_actual("Points + Rebounds + Assists", t, "NBA") == 54
    assert results._player_actual("Steals + Blocks", t, "NBA") == 3
    assert results._player_actual("Double Double", t, "NBA") == 1
    assert results._player_actual("Triple Double", t, "NBA") == 1
    d = NBA_BOX_STATS["DOUBLE"]
    assert results._player_actual("Double Double", d, "NBA") == 1
    assert results._player_actual("Triple Double", d, "NBA") == 0
    q = NBA_BOX_STATS["QUIET"]
    assert results._player_actual("Double Double", q, "NBA") == 0
    assert results._player_actual("Mystery Stat", q, "NBA") is None


def test_wnba_triple_double_is_graded_too():
    assert results._player_actual("Triple Double", NBA_BOX_STATS["TRIPLE"], "WNBA") == 1


def test_nba_uses_espn_basketball_path_and_espn_codes_match_ledger_selection():
    assert results.SPORT_PATHS["NBA"] == "basketball/nba"
    event = results.FinalEvent(
        "e1", "NBA", datetime(2026, 10, 21).date(), "NY", "GS", 101.0, 110.0, {}
    )
    # Outlier selections use tricodes; ESPN reports NY / GS.
    assert results._event_match(event, "NYK @ GSW Total O/U OVER 210.5")
    assert not results._event_match(event, "LAL @ GSW Total O/U OVER 210.5")


def test_nba_end_to_end_collects_total_player_prop_and_td(tmp_path):
    db = tmp_path / "feedback.sqlite3"
    feedback.initialize_database(db)
    summary_payload = {
        "boxscore": {
            "players": [
                {
                    "statistics": [
                        {
                            "name": "statistics",
                            "labels": ["MIN", "FG", "3PT", "REB", "AST", "PTS", "STL", "BLK"],
                            "athletes": [
                                {
                                    "athlete": {"displayName": "Jalen Brunson Jr."},
                                    "stats": ["38", "11-22", "4-9", "12", "11", "31", "2", "1"],
                                }
                            ],
                        }
                    ]
                }
            ]
        }
    }
    board = _scoreboard()
    comp = board["events"][0]["competitions"][0]["competitors"]
    comp[0]["team"]["abbreviation"] = "NY"
    comp[0]["score"] = "101"
    comp[1]["team"]["abbreviation"] = "GS"
    comp[1]["score"] = "110"
    with feedback.open_database(db) as conn:
        _seed(conn, "total", "NYK @ GSW Total O/U UNDER 215.5", "GAMELINE", "215.5")
        _seed(conn, "td", "Jalen Brunson Jr. - Triple Double OVER 0.5", "PLAYER_PROP", "0.5")
        conn.execute("UPDATE market_snapshots SET sport = 'NBA'")

        def fake_fetch(url: str) -> dict:
            assert "/basketball/nba/" in url
            return summary_payload if "/summary?" in url else board

        rows, summary = results.collect_settlement_rows(
            conn, ["NBA"], lookback_days=3, now=NOW, fetch_json=fake_fetch
        )
    assert summary["settlement_rows"] == 2
    by_market = {row["market_id"]: row for row in rows}
    assert by_market["market-total"]["actual_result"] == "211"
    assert by_market["market-total"]["win_loss_push"] == "W"
    assert by_market["market-td"]["actual_result"] == "1"
    assert by_market["market-td"]["win_loss_push"] == "W"


def _event_with(*names):
    return results.FinalEvent(
        "e1", "NBA", datetime(2026, 10, 21).date(), "NY", "BOS", 100.0, 110.0,
        {results._token(n): {"PTS": 20.0} for n in names},
    )


def test_player_match_is_suffix_insensitive_in_both_directions():
    # ledger name without the suffix, box score with it (and the reverse)
    event = _event_with("Jaren Jackson Jr.", "Gary Payton")
    assert results._player_boxscore_key(event, "Jaren Jackson - PTS OVER 20.5") == "JARENJACKSONJR"
    assert results._player_boxscore_key(event, "Gary Payton II - PTS OVER 5.5") == "GARYPAYTON"
    assert results._player_boxscore_key(event, "Jaren Jackson Jr. - PTS OVER 20.5") == "JARENJACKSONJR"


def test_suffix_matching_refuses_ambiguous_names():
    event = _event_with("Gary Payton", "Gary Payton II")
    # exact full-name hit still wins, and a bare name matching two keys is not guessed
    assert results._player_boxscore_key(event, "Gary Payton II - PTS OVER 5.5") == "GARYPAYTONII"
    assert results._player_boxscore_key(event, "Gary Payton - PTS OVER 5.5") == "GARYPAYTON"
    twin = _event_with("Larry Nance Jr.", "Larry Nance Sr.")
    assert results._player_boxscore_key(twin, "Larry Nance - PTS OVER 5.5") is None


def test_double_and_triple_double_are_unsupported_when_a_category_is_missing():
    stats = {"PTS": 12, "REB": 9, "AST": 4}  # no STL/BLK in the box score
    assert results._player_actual("Double Double", stats, "NBA") is None
    assert results._player_actual("Triple Double", stats, "NBA") is None


def _scored_event():
    """ATL 86 at WSH 92: game total 178, home margin 6, home team total 92."""
    return results.FinalEvent(
        provider_event_id="1",
        sport="WNBA",
        event_date=NOW.date(),
        away="ATL",
        home="WSH",
        away_score=86.0,
        home_score=92.0,
        players={},
    )


def test_period_scoped_lines_are_skipped_not_graded_off_the_full_game():
    """A half/quarter line cannot be settled from a final box score, so skip it.

    ``normalize_games`` keeps period markets and records their ``scope``
    (see ``test_games.test_scope_metadata_preserved``), so such a selection can
    exist. Grading one off the full-game result books a wrong W/L into the
    ledger, which ``calibration.py`` and ``feedback_reporting.py`` then treat as
    a real outcome. Returning None leaves the row unsettled, which is this
    module's documented behaviour for anything it cannot grade.
    """
    event = _scored_event()
    for selection, line in (
        ("ATL @ WAS 1st Half Total OVER 90.5", "90.5"),
        ("ATL @ WAS 2nd Half Total UNDER 88.5", "88.5"),
        ("ATL @ WAS 1st Quarter Total UNDER 45.5", "45.5"),
        ("ATL @ WAS 1H Spread HOME -2", "-2"),
        ("ATL @ WAS 2H Money Line AWAY 0", "0"),
        ("ATL @ WAS 1st 5 Innings Total O/U OVER 4.5", "4.5"),
    ):
        row = {"selection": selection, "line": line, "market_type": "GAMELINE"}
        assert results._grade_row(row, event) is None, selection
    # the full-game equivalents still grade
    assert results._grade_row(
        {"selection": "ATL @ WAS Total O/U OVER 170.5", "line": "170.5",
         "market_type": "GAMELINE"},
        event,
    ) == (178.0, "W")  # fmt: skip
    assert results._grade_row(
        {"selection": "ATL @ WAS Spread HOME -2", "line": "-2", "market_type": "GAMELINE"},
        event,
    ) == (6.0, "W")  # fmt: skip


def test_a_team_total_is_never_graded_off_the_game_total():
    """"<matchup> <team> Team Total" must not fall through to the game-total branch.

    The bare ``TOTAL`` alternative in the game-total pattern used to match the
    "Total" inside "Team Total", grading an 87.5 team total off the game's 178.
    A team total is graded from one team's score or not at all.
    """
    event = _scored_event()
    for side, _ in (("OVER", None), ("UNDER", None)):
        row = {
            "selection": f"ATL @ WAS WSH Team Total {side} 87.5",
            "line": "87.5",
            "market_type": "TEAM_PROP",
        }
        assert results._grade_row(row, event) is None, side
    # the unprefixed form is still graded off the team's own score
    assert results._grade_row(
        {"selection": "WSH Team Total OVER 87.5", "line": "87.5", "market_type": "TEAM_PROP"},
        event,
    ) == (92.0, "W")  # fmt: skip


EARLY_DH = "2026-08-07T21:05:00Z"  # 17:05 ET
LATE_DH = "2026-08-07T23:10:00Z"  # 19:10 ET


def _mlb_schedule_game(
    game_pk: int,
    game_date: str,
    away_score: int,
    home_score: int,
    *,
    final: bool,
) -> dict:
    return {
        "gamePk": game_pk,
        "gameDate": game_date,
        "status": {"abstractGameState": "Final" if final else "Live"},
        "teams": {
            "away": {"score": away_score, "team": {"abbreviation": "NYY"}},
            "home": {"score": home_score, "team": {"abbreviation": "BOS"}},
        },
    }


def _seed_mlb_total(
    conn: sqlite3.Connection,
    suffix: str,
    selection: str,
    line: str,
    starts_at: str,
) -> None:
    snapshot_id = f"snapshot-{suffix}"
    conn.execute(
        """
        INSERT INTO market_snapshots (
            snapshot_id, captured_at, sport, event_id, market_id, outcome_id,
            selection, line, price, book, market_type, event_starts_at, created_at
        ) VALUES (?, ?, 'MLB', ?, ?, ?, ?, ?, -110, 'Book', 'GAMELINE', ?, ?)
        """,
        (
            snapshot_id,
            "2026-08-07T16:00:00+00:00",
            f"event-{suffix}",
            f"market-{suffix}",
            f"outcome-{suffix}",
            selection,
            line,
            starts_at,
            "2026-08-07T16:00:00+00:00",
        ),
    )
    conn.execute(
        """
        INSERT INTO decisions (
            decision_id, snapshot_id, pipeline_verdict, final_verdict, units,
            created_at, updated_at
        ) VALUES (?, ?, 'PLAY', 'PLAY', 1, ?, ?)
        """,
        (f"decision-{suffix}", snapshot_id, NOW.isoformat(), NOW.isoformat()),
    )


def _collect_doubleheader(tmp_path, *, late_final: bool):
    db = tmp_path / "feedback.sqlite3"
    feedback.initialize_database(db)
    games = [
        _mlb_schedule_game(746001, EARLY_DH, 2, 1, final=True),
        _mlb_schedule_game(746002, LATE_DH, 10, 8, final=late_final),
    ]
    with feedback.open_database(db) as conn:
        _seed_mlb_total(conn, "early", "NYY @ BOS Total O/U OVER 8.5", "8.5", EARLY_DH)
        _seed_mlb_total(conn, "late", "NYY @ BOS Total O/U OVER 9.5", "9.5", LATE_DH)

        def fake_fetch(url: str) -> dict:
            if "/boxscore" in url:
                return {}
            return {"dates": [{"date": "2026-08-07", "games": games}]}

        return results.collect_settlement_rows(
            conn, ["MLB"], lookback_days=3, now=NOW, fetch_json=fake_fetch
        )


def test_mlb_doubleheader_totals_grade_on_their_own_finals(tmp_path):
    """Each NYY@BOS total settles on the final that started with that row.

    Both games share away/home labels. The early total is the 2-1 game and the
    late total is the 10-8 game; grading either off the other books the wrong
    result.
    """
    rows, summary = _collect_doubleheader(tmp_path, late_final=True)

    assert summary["unmatched_event_count"] == 0
    assert summary["settlement_rows"] == 2
    by_market = {row["market_id"]: row for row in rows}
    assert by_market["market-early"]["actual_result"] == "3"
    assert by_market["market-late"]["actual_result"] == "18"
    assert by_market["market-late"]["win_loss_push"] == "W"


def test_mlb_doubleheader_live_game_stays_unsettled(tmp_path):
    """A still-live twin must not inherit the finished game's 2-1 total.

    OVER 9.5 on the night game would be booked as a loss against 3 runs if the
    only final with those team labels were accepted.
    """
    rows, summary = _collect_doubleheader(tmp_path, late_final=False)

    assert summary["settlement_rows"] == 1
    assert summary["unmatched_event_count"] == 1
    assert rows[0]["market_id"] == "market-early"
    assert rows[0]["actual_result"] == "3"
    assert all(row["market_id"] != "market-late" for row in rows)
