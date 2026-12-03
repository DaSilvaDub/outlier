"""CTG player on/off -> a shadow injury-impact number (net rating points per 100 possessions).

The hub's ``ONOFF_<date>.json`` holds each player's on/off ``Diff #`` (team net rating with him on
the floor minus off) and ``MIN``. Early-season samples swing wildly, so the diff is shrunk toward
zero by minutes, then scaled by the share of team minutes the player plays. Only *fresh* absences
count, because older ones are already in the team's recent results. This is read-only shadow data.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from outlier_nba.ingest import ctg_onoff as co
from outlier_nba.ingest.espn_slate import InjuryNote

NOW = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
FRESH = NOW - timedelta(hours=3)


def _doc(team_id=8, rows=None, url=None):
    rows = rows if rows is not None else [
        {"Player": "Jamal Murray", "MIN": 660, "Diff #": 27.7, "ctg_source_url": url},
        {"Player": "Nikola Jokić", "MIN": 700, "Diff #": 17.1, "ctg_source_url": url},
        {"Player": "Bench Guy", "MIN": 40, "Diff #": -25.0, "ctg_source_url": url},
    ]
    url = url or f"https://cleaningtheglass.com/stats/team/{team_id}/onoff#tab-team_efficiency"
    for r in rows:
        r["ctg_source_url"] = url
    return {
        "team": "DEN", "team_id": team_id, "page_type": "onoff",
        "season_views": {"regular_season": {"four_factors": rows}},
    }  # fmt: skip


def _write(tmp_path, doc, rel="Current_Matchups/CLEANING_THE_GLASS/DEN/CLEANINGdaGLASS"):
    folder = tmp_path / rel
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "ONOFF_12_01_2026.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_rows_carry_name_key_minutes_and_diff(tmp_path):
    rows = co.load_onoff(_write(tmp_path, _doc()), team_id=8)

    murray = next(r for r in rows if r.key == "jamal murray")
    assert (murray.minutes, murray.diff) == (660, 27.7)
    assert any(r.key == "nikola jokic" for r in rows)  # accents folded by name_key


def test_a_file_scraped_from_another_team_is_rejected(tmp_path):
    toronto = _doc(team_id=8, url="https://cleaningtheglass.com/stats/team/28/onoff")
    path = _write(tmp_path, toronto)

    with pytest.raises(co.OnOffRejected, match="team"):
        co.load_onoff(path, team_id=8)


def test_a_league_table_or_empty_file_is_rejected(tmp_path):
    with pytest.raises(co.OnOffRejected):
        co.load_onoff(_write(tmp_path, _doc(rows=[])), team_id=8)


def test_newest_file_per_team_is_found_in_both_hub_locations(tmp_path):
    old = _write(tmp_path, _doc(), rel="TEAMS/DEN/CLEANINGdaGLASS")
    old.rename(old.with_name("ONOFF_03_24_2026.json"))
    new = _write(tmp_path, _doc())

    found = co.find_onoff_files(tmp_path)

    assert found == {"DEN": new}


def test_shrinkage_pulls_a_small_sample_toward_zero_and_keeps_a_big_one():
    small = co.shrunk_diff(minutes=40, diff=-25.0)
    big = co.shrunk_diff(minutes=700, diff=17.1)

    assert abs(small) < 3  # 40 minutes says almost nothing
    assert 9 < big < 17.1  # 700 minutes keeps most of it, never more than the raw value


def test_minutes_share_uses_team_minutes_from_the_roster_total(tmp_path):
    rows = co.load_onoff(_write(tmp_path, _doc()), team_id=8)

    shares = co.minute_shares(rows)

    assert shares["jamal murray"] == pytest.approx(660 / (1400 / 5))


def _note(player, status="Out", reported=FRESH, priority=1):
    return InjuryNote(player, status, reported, "", priority=priority)


def test_a_fresh_out_star_costs_the_team_net_rating(tmp_path):
    rows = co.load_onoff(_write(tmp_path, _doc()), team_id=8)

    impact = co.injury_impact(rows, [_note("Jamal Murray")], now=NOW, fresh_hours=36)

    assert impact.net_rating_change < -3
    assert [p.player for p in impact.players] == ["Jamal Murray"]


def test_a_questionable_player_counts_half_and_stale_or_probable_count_zero(tmp_path):
    rows = co.load_onoff(_write(tmp_path, _doc()), team_id=8)
    out = co.injury_impact(rows, [_note("Jamal Murray")], now=NOW, fresh_hours=36)

    quest = co.injury_impact(rows, [_note("Jamal Murray", "Questionable")], now=NOW, fresh_hours=36)
    stale = co.injury_impact(
        rows, [_note("Jamal Murray", reported=NOW - timedelta(days=9))], now=NOW, fresh_hours=36
    )
    probable = co.injury_impact(rows, [_note("Jamal Murray", "Probable")], now=NOW, fresh_hours=36)

    assert quest.net_rating_change == pytest.approx(out.net_rating_change * 0.5)
    assert stale.net_rating_change == 0 and probable.net_rating_change == 0


def test_a_player_with_no_on_off_row_is_reported_not_guessed(tmp_path):
    rows = co.load_onoff(_write(tmp_path, _doc()), team_id=8)

    impact = co.injury_impact(rows, [_note("Rookie Nobody")], now=NOW, fresh_hours=36)

    assert impact.net_rating_change == 0
    assert impact.unmatched == ["Rookie Nobody"]


def test_no_on_off_data_for_the_team_is_unknown_not_zero():
    impact = co.injury_impact(None, [_note("Jamal Murray")], now=NOW, fresh_hours=36)

    assert impact.net_rating_change is None


# --- slate receipt ------------------------------------------------------------------


def test_receipt_reports_each_slate_team_and_why_one_has_no_number(tmp_path):
    _write(tmp_path, _doc())  # DEN is valid; no file for BOS
    injuries = {"DEN": [_note("Jamal Murray")], "BOS": [_note("Some Star")]}

    receipt = co.slate_receipt(tmp_path, injuries, now=NOW, fresh_hours=36)

    den, bos = receipt["teams"]["DEN"], receipt["teams"]["BOS"]
    assert den["net_rating_change"] < -3 and den["players"][0]["player"] == "Jamal Murray"
    assert bos["net_rating_change"] is None and "no on/off file" in bos["reason"]
    assert receipt["source"] == "ctg_onoff_shadow"


def test_receipt_flags_a_rejected_file_instead_of_using_it(tmp_path):
    _write(tmp_path, _doc(team_id=8, url="https://cleaningtheglass.com/stats/team/28/onoff"))

    receipt = co.slate_receipt(tmp_path, {"DEN": [_note("Jamal Murray")]}, now=NOW, fresh_hours=36)

    den = receipt["teams"]["DEN"]
    assert den["net_rating_change"] is None and "other than" in den["reason"]


def test_receipt_survives_a_missing_hub(tmp_path):
    receipt = co.slate_receipt(
        tmp_path / "nope", {"DEN": [_note("Jamal Murray")]}, now=NOW, fresh_hours=36
    )

    assert receipt["teams"]["DEN"]["net_rating_change"] is None
