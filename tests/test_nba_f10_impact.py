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
from outlier_nba.outlier_feeds import UNCERTAIN_STATUSES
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
    # (net_rating_change, off_total_delta, modeled_player_keys); off delta is
    # round(max(-3.5, 0.45 * net), 2) for a negative net and 0.0 otherwise.
    assert sr._ctg_team_adjustments(impact, "DET") == (
        -3.5,
        -1.57,
        frozenset({"cade cunningham"}),
    )
    assert sr._ctg_team_adjustments(impact, "MEM") == (0.0, 0.0, frozenset())
    assert sr._ctg_team_adjustments(None, "DET") == (0.0, 0.0, frozenset())


def _fetch_players(players, team_ids=None):
    client = _Client({})
    client.fetch_team_injuries = lambda league, team_id, players=players: {"players": players}
    return oi.fetch_injury_notes(client, team_ids or {"SAS": "t-sas"})


def _blocks(draws, listings):  # noqa: F811
    return all(_f10(sr.evaluate_game(draws, _game(), listings, (), now=NOW, cfg=CFG)))


def test_an_untimestamped_block_does_not_replace_a_fresh_espn_block(draws):  # noqa: F811
    """Priority-1 Out with no parseable lastUpdated must not clear a fresh ESPN block.

    The Outlier note's reported time is None, so blocks_game is false, and merge used to
    lay that answer over ESPN. The team is a failed answer; ESPN stays and still blocks.
    """
    espn_note = _note(None)
    assert espn_note.blocks_game(NOW, CFG.fresh_injury_hours, CFG.max_blocking_priority)
    espn = {"SAS": [espn_note]}
    injuries = (
        {"status": "Out", "injury": "Knee"},
        {"status": "Out", "lastUpdated": None, "injury": "Knee"},
        {"status": "Out", "lastUpdated": "", "injury": "Knee"},
        {"status": "Out", "lastUpdated": "not-a-date", "injury": "Knee"},
    )
    for injury in injuries:
        for priority in (1, 3, None):
            player = {
                "firstName": "Victor",
                "lastName": "Wembanyama",
                "priority": priority,
                "injury": injury,
            }
            notes, failed = _fetch_players([player])
            merged = oi.merge_injuries(espn, notes)
            assert _blocks(draws, merged["SAS"]), (injury.get("lastUpdated", "<missing>"), priority)
            assert failed == ["SAS"] and "SAS" not in notes, (injury, priority)
            assert merged["SAS"] == espn["SAS"]


def test_one_untimestamped_block_fails_the_team_beside_a_harmless_teammate(draws):  # noqa: F811
    good = _player("A", "B", "Probable", 1, updated=FRESH.isoformat())
    bad = {
        "firstName": "C",
        "lastName": "D",
        "priority": 2,
        "injury": {"status": "Out", "injury": "Knee"},
    }
    notes, failed = _fetch_players([good, bad])
    espn = {"SAS": [_note(None)]}
    merged = oi.merge_injuries(espn, notes)

    assert failed == ["SAS"] and "SAS" not in notes
    assert merged["SAS"] == espn["SAS"]
    assert _blocks(draws, merged["SAS"])


def test_a_lowercased_block_without_a_timestamp_keeps_espn(draws):  # noqa: F811
    player = {
        "firstName": "A",
        "lastName": "B",
        "priority": 1,
        "injury": {"status": "questionable", "injury": "Ankle"},
    }
    notes, failed = _fetch_players([player])
    espn = {"SAS": [_note(None)]}
    merged = oi.merge_injuries(espn, notes)

    assert failed == ["SAS"] and "SAS" not in notes
    assert merged["SAS"] == espn["SAS"]
    assert _blocks(draws, merged["SAS"])


def test_uncertain_statuses_are_canonicalized_before_the_gate(draws):  # noqa: F811
    cases = (
        ("questionable", "Questionable"),
        ("QUESTIONABLE", "Questionable"),
        ("doubtful", "Doubtful"),
        ("day-to-day", "Day-To-Day"),
        ("DAY-TO-DAY", "Day-To-Day"),
        ("game time decision", "Questionable"),
        ("day to day", "Day-To-Day"),
        ("OUT", "Out"),
        ("Day-To-Day", "Day-To-Day"),
        ("Doubtful", "Doubtful"),
        ("Questionable", "Questionable"),
    )
    assert {raw.lower() for raw in UNCERTAIN_STATUSES} <= {raw.lower() for raw, _ in cases}
    bad = []
    for raw, canon in cases:
        notes, failed = _fetch_players([_player("A", "B", raw, 1, updated=FRESH.isoformat())])
        listing = notes.get("SAS") or []
        status = listing[0].status if listing else None
        blocked = bool(listing) and _blocks(draws, listing)
        if failed or status != canon or not blocked:
            bad.append((raw, status, canon, list(failed), blocked))
    assert bad == []


def test_only_the_untimestamped_team_falls_back_to_espn(draws):  # noqa: F811
    by_team = {
        "t-sas": [
            {"firstName": "V", "lastName": "W", "priority": 1, "injury": {"status": "Out"}}
        ],
        "t-gsw": [_player("S", "C", "Out", 1, updated=FRESH.isoformat())],
    }

    class Client:
        def fetch_team_injuries(self, league, team_id):
            return {"players": by_team[team_id]}

    notes, failed = oi.fetch_injury_notes(Client(), {"SAS": "t-sas", "GSW": "t-gsw"})
    espn = {"SAS": [_note(None)], "GSW": [_note(None)]}
    merged = oi.merge_injuries(espn, notes)

    assert failed == ["SAS"] and set(notes) == {"GSW"}
    assert merged["SAS"] == espn["SAS"]
    assert (merged["GSW"][0].player, merged["GSW"][0].status) == ("S C", "Out")
    assert _blocks(draws, merged["SAS"])
    assert _blocks(draws, merged["GSW"])


def test_a_stale_parseable_block_still_answers_and_does_not_block(draws):  # noqa: F811
    stale = (NOW - timedelta(days=9)).isoformat()
    notes, failed = _fetch_players([_player("A", "B", "Out", 1, updated=stale)])

    assert failed == [] and notes["SAS"][0].status == "Out"
    assert notes["SAS"][0].reported is not None
    assert not _blocks(draws, notes["SAS"])


def test_a_nonblocking_status_without_a_timestamp_still_answers():
    player = {"firstName": "A", "lastName": "B", "priority": 1, "injury": {"status": "Probable"}}
    notes, failed = _fetch_players([player])

    assert failed == []
    assert (notes["SAS"][0].status, notes["SAS"][0].reported) == ("Probable", None)


def test_an_explicit_empty_list_still_clears_a_fresh_espn_block(draws):  # noqa: F811
    notes, failed = _fetch_players([])
    merged = oi.merge_injuries({"SAS": [_note(None)]}, notes)

    assert failed == [] and notes["SAS"] == []
    assert merged["SAS"] == []
    assert not _blocks(draws, merged["SAS"])
