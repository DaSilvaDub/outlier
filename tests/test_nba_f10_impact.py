"""Impact-weighted F10: only an important player's fresh listing blocks a game.

Outlier ranks each injured player with ``priority`` (1 and 2 are stars and key rotation, 3 is
depth). F10 used to reject a game for any fresh Out/Day-To-Day listing, which blocked 26 of 30
teams on a normal night. Now a listing blocks only when its priority is at most
``SlateConfig.max_blocking_priority`` (2). A listing with no priority fails closed and blocks,
and ``max_blocking_priority=None`` restores the old blanket rule.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from outlier_nba import slate_report as sr
from outlier_nba.ingest import outlier_injuries as oi
from outlier_nba.ingest.espn_slate import InjuryNote
from tests.test_nba_slate_report import CFG, NOW, _game, draws  # noqa: F401  (fixture re-export)

FRESH = NOW - timedelta(hours=3)


def _note(priority, status="Out", reported=FRESH):
    return InjuryNote("Some Player", status, reported, "", priority=priority)


def _f10(cands):
    return [any(f.startswith("F10") for f in c.fails) for c in cands]


def test_a_fresh_depth_player_does_not_block_the_game(draws):  # noqa: F811
    cands = sr.evaluate_game(draws, _game(), (_note(3),), (), now=NOW, cfg=CFG)

    assert not any(_f10(cands))


def test_a_fresh_star_or_key_rotation_player_blocks_either_side(draws):  # noqa: F811
    for priority in (1, 2):
        for home, away in (((_note(priority),), ()), ((), (_note(priority),))):
            cands = sr.evaluate_game(draws, _game(), home, away, now=NOW, cfg=CFG)
            assert all(_f10(cands)), priority


def test_an_unranked_listing_fails_closed(draws):  # noqa: F811
    cands = sr.evaluate_game(draws, _game(), (_note(None),), (), now=NOW, cfg=CFG)

    assert all(_f10(cands))


def test_the_blanket_rule_is_available_by_config(draws):  # noqa: F811
    blanket = replace(CFG, max_blocking_priority=None)

    cands = sr.evaluate_game(draws, _game(), (_note(3),), (), now=NOW, cfg=blanket)

    assert all(_f10(cands))


def test_the_default_config_is_impact_weighted():
    assert sr.SlateConfig().max_blocking_priority == 2


def test_a_probable_or_stale_listing_still_never_blocks(draws):  # noqa: F811
    probable = _note(1, status="Probable")
    stale = _note(1, reported=NOW - timedelta(days=9))

    cands = sr.evaluate_game(draws, _game(), (probable, stale), (), now=NOW, cfg=CFG)

    assert not any(_f10(cands))


# --- Outlier injuries -> InjuryNote -------------------------------------------------


def _player(first, last, status, priority, updated="2026-10-21T17:00:00-0800"):
    injury = {"status": status, "lastUpdated": updated, "injury": "Ankle"}
    return {"firstName": first, "lastName": last, "priority": priority, "injury": injury}


class _Client:
    def __init__(self, by_team, fail=()):
        self.by_team, self.fail, self.calls = by_team, set(fail), []

    def fetch_team_injuries(self, league, team_id):
        self.calls.append((league, team_id))
        if team_id in self.fail:
            raise RuntimeError("boom")
        return {"players": self.by_team.get(team_id, [])}


SCHEDULE = {
    "events": [
        {"home": {"alias": "SAS", "teamId": "t-sas"}, "away": {"alias": "GSW", "teamId": "t-gsw"}},
        {"home": {"alias": "NYK", "teamId": "t-nyk"}, "away": {"alias": "LAL", "teamId": "t-lal"}},
    ]
}


def test_team_ids_are_keyed_by_canonical_tricode():
    ids = oi.team_ids_from_schedule(SCHEDULE)

    assert ids == {"SAS": "t-sas", "GSW": "t-gsw", "NYK": "t-nyk", "LAL": "t-lal"}


def test_notes_carry_priority_status_and_an_instant_with_offset():
    client = _Client({"t-sas": [_player("Victor", "Wembanyama", "Questionable", 1)]})

    notes, failed = oi.fetch_injury_notes(client, {"SAS": "t-sas"})

    assert failed == []
    (note,) = notes["SAS"]
    assert (note.player, note.status, note.priority) == ("Victor Wembanyama", "Questionable", 1)
    assert note.reported == datetime(2026, 10, 22, 1, 0, tzinfo=UTC)


def test_game_time_decision_is_treated_as_questionable():
    client = _Client({"t-sas": [_player("A", "B", "Game Time Decision", 2)]})

    notes, _ = oi.fetch_injury_notes(client, {"SAS": "t-sas"})

    assert notes["SAS"][0].status == "Questionable"


def test_a_failed_team_fetch_is_reported_and_left_out():
    client = _Client({"t-sas": [_player("A", "B", "Out", 1)]}, fail={"t-gsw"})

    notes, failed = oi.fetch_injury_notes(client, {"SAS": "t-sas", "GSW": "t-gsw"})

    assert "GSW" in failed and "GSW" not in notes and "SAS" in notes


def test_merge_prefers_outlier_per_team_and_falls_back_to_espn():
    espn = {"SAS": [_note(None)], "GSW": [_note(None)]}
    outlier = {"SAS": [_note(3)]}

    merged = oi.merge_injuries(espn, outlier)

    assert merged["SAS"] == outlier["SAS"]  # Outlier replaces ESPN for a team it answered
    assert merged["GSW"] == espn["GSW"]  # a team Outlier did not answer keeps ESPN


def test_a_team_outlier_answered_with_no_listings_is_clear_not_espn():
    espn = {"SAS": [_note(None)]}

    merged = oi.merge_injuries(espn, {"SAS": []})

    assert merged["SAS"] == []


def test_malformed_player_responses_are_failures_not_clear_answers():
    for bad in ({}, {"players": None}, {"players": [None]}, {"players": "x"}, {"players": [1]}):
        client = _Client({})
        client.fetch_team_injuries = lambda league, team_id, bad=bad: bad

        notes, failed = oi.fetch_injury_notes(client, {"SAS": "t-sas"})

        assert failed == ["SAS"] and "SAS" not in notes, bad


def test_an_explicit_empty_player_list_is_still_a_clear_answer():
    client = _Client({"t-sas": []})

    notes, failed = oi.fetch_injury_notes(client, {"SAS": "t-sas"})

    assert failed == [] and notes["SAS"] == []


def test_ruled_out_statuses_are_normalised_to_out_so_f10_sees_them(draws):  # noqa: F811
    for raw in ("Out For Season", "Injured Reserve", "Suspended"):
        client = _Client({"t-sas": [_player("A", "B", raw, 1, updated=FRESH.isoformat())]})
        notes, _ = oi.fetch_injury_notes(client, {"SAS": "t-sas"})

        assert notes["SAS"][0].status == "Out", raw
        cands = sr.evaluate_game(draws, _game(), notes["SAS"], (), now=NOW, cfg=CFG)
        assert all(_f10(cands)), raw


def test_modeled_fresh_injury_clears_f10_while_unmodeled_still_blocks(draws):  # noqa: F811
    star = InjuryNote("Victor Wembanyama", "Out", FRESH, "", priority=1)
    cands_cleared = sr.evaluate_game(
        draws,
        _game(),
        (star,),
        (),
        now=NOW,
        cfg=CFG,
        modeled_players_home=frozenset({"victor wembanyama"}),
    )
    assert not any(_f10(cands_cleared))

    unmatched = InjuryNote("Mystery Rookie", "Out", FRESH, "", priority=None)
    cands_blocked = sr.evaluate_game(
        draws,
        _game(),
        (star, unmatched),
        (),
        now=NOW,
        cfg=CFG,
        modeled_players_home=frozenset({"victor wembanyama"}),
    )
    assert all(_f10(cands_blocked))


def test_ctg_team_adjustments_parses_net_delta_and_modeled_players():
    impact = {
        "teams": {
            "DET": {"net_rating_change": -3.5, "players": [{"player": "Cade Cunningham"}]},
            "MEM": {"net_rating_change": None, "players": []},
        }
    }
    assert sr._ctg_team_adjustments(impact, "DET") == (-3.5, frozenset({"cade cunningham"}))
    assert sr._ctg_team_adjustments(impact, "MEM") == (0.0, frozenset())
    assert sr._ctg_team_adjustments(None, "DET") == (0.0, frozenset())
