"""CTG player on/off -> a shadow injury-impact number (net rating points per 100 possessions).

The hub's ``ONOFF_<date>.json`` holds each player's on/off ``Diff #`` (team net rating with him on
the floor minus off) and ``MIN``. Only *fresh* absences count, because older ones are already in
the team's recent results. This is read-only shadow data.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from outlier_nba.ingest import ctg_onoff as co
from outlier_nba.ingest.ctg_hubfiles import num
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
    old.rename(old.with_name("ONOFF_10_15_2026.json"))
    new = _write(tmp_path, _doc())

    found = co.find_onoff_files(tmp_path, as_of=NOW)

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


def test_minute_share_above_one_is_not_capped(tmp_path):
    rows = co.load_onoff(_write(tmp_path, _doc()), team_id=8)

    impact = co.injury_impact(rows, [_note("Jamal Murray")], now=NOW, fresh_hours=36)

    share = 660 / (1400 / 5)
    assert share > 1
    assert impact.players[0].minute_share == pytest.approx(share)
    assert impact.net_rating_change == pytest.approx(-co.shrunk_diff(660, 27.7) * share)


def test_a_minutes_row_without_a_diff_makes_the_file_unusable(tmp_path):
    rows = [
        {"Player": "Jamal Murray", "MIN": 660, "Diff #": 27.7},
        {"Player": "Bench Guy", "MIN": 400},
    ]
    _write(tmp_path, _doc(rows=rows))

    with pytest.raises(co.OnOffRejected, match="diff"):
        co.load_onoff(next(tmp_path.rglob("ONOFF_*.json")), team_id=8)
    den = co.slate_receipt(
        tmp_path, {"DEN": [_note("Jamal Murray")]}, now=NOW, fresh_hours=36
    )["teams"]["DEN"]
    assert den["net_rating_change"] is None and "diff" in den["reason"]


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
    _write(tmp_path, _doc())
    rows = co.load_onoff(next(tmp_path.rglob("ONOFF_*.json")), team_id=8)

    solo = co.injury_impact(rows, [_note("Rookie Nobody")], now=NOW, fresh_hours=36)
    mixed = co.injury_impact(
        rows, [_note("Jamal Murray"), _note("Rookie Nobody")], now=NOW, fresh_hours=36
    )

    assert solo.net_rating_change is None and solo.unmatched == ["Rookie Nobody"]
    assert mixed.net_rating_change is None and mixed.unmatched == ["Rookie Nobody"]
    team = co.slate_receipt(
        tmp_path, {"DEN": [_note("Rookie Nobody")]}, now=NOW, fresh_hours=36
    )["teams"]["DEN"]
    assert team["net_rating_change"] is None
    assert team["unmatched"] == ["Rookie Nobody"]
    assert "no on/off row" in team["reason"]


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


@pytest.mark.parametrize(
    "raw",
    [
        "nan", "NaN", "inf", "+inf", "-inf", "Infinity", "-", "\u2014", "none", "",
        float("nan"), float("inf"), float("-inf"),
    ],
)
def test_num_blanks_non_finite_values_and_dash_tokens(raw):
    assert num(raw) is None


def test_num_still_reads_signed_numbers_and_percents():
    assert num("+3.9") == 3.9
    assert num("28.9%") == 28.9
    assert num(-2.5) == -2.5


def test_a_nan_diff_does_not_reach_the_receipt(tmp_path):
    _write(tmp_path, _doc(rows=[{"Player": "Jamal Murray", "MIN": 660, "Diff #": "nan"}]))

    receipt = co.slate_receipt(tmp_path, {"DEN": [_note("Jamal Murray")]}, now=NOW, fresh_hours=36)

    assert "NaN" not in json.dumps(receipt)
    assert receipt["teams"]["DEN"]["net_rating_change"] is None


def test_receipt_survives_a_missing_hub(tmp_path):
    receipt = co.slate_receipt(
        tmp_path / "nope", {"DEN": [_note("Jamal Murray")]}, now=NOW, fresh_hours=36
    )

    assert receipt["teams"]["DEN"]["net_rating_change"] is None


# --- last season's on/off as the shrinkage prior ------------------------------------


def _prior_doc(rows=None, team_id=8):
    rows = rows if rows is not None else [
        {"Player": "Jamal Murray", "MIN": 2646, "Diff #": 7.2},
        {"Player": "Nikola Jokić", "MIN": 2262, "Diff #": 16.3},
    ]
    doc = _doc(team_id=team_id, rows=rows)
    return doc


def _write_prior(tmp_path, doc=None):
    folder = tmp_path / "Current_Matchups/CLEANING_THE_GLASS/DEN/CLEANINGdaGLASS"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "SEASON2025_ONOFF_12_04_2026.json"
    path.write_text(json.dumps(doc or _prior_doc()), encoding="utf-8")
    return path


def test_with_no_prior_the_blend_is_the_old_shrink_toward_zero():
    assert co.blended_diff(660, 27.7) == pytest.approx(co.shrunk_diff(660, 27.7))


def test_a_positive_prior_pulls_a_hot_start_less_far_toward_zero():
    cold = co.blended_diff(660, 27.7)
    with_prior = co.blended_diff(660, 27.7, prior_minutes=2646, prior_diff=7.2)

    prior_mean = co.shrunk_diff(2646, 7.2)
    assert with_prior == pytest.approx((660 * 27.7 + 500 * prior_mean) / (660 + 500))
    assert with_prior > cold  # his prior is positive, so there is less to shrink away


def test_a_negative_prior_pulls_a_hot_start_down_more():
    assert co.blended_diff(300, 20.0, prior_minutes=2500, prior_diff=-6.0) < co.blended_diff(300, 20.0)


def test_a_player_with_few_minutes_this_year_leans_on_a_long_prior():
    blended = co.blended_diff(40, -25.0, prior_minutes=2600, prior_diff=9.0)

    assert blended > co.shrunk_diff(40, -25.0)  # last season's 2600 minutes outweigh 40 now


def test_prior_files_are_found_and_never_mistaken_for_the_current_season(tmp_path):
    current = _write(tmp_path, _doc())
    prior = _write_prior(tmp_path)

    assert co.find_prior_onoff_files(tmp_path) == {"DEN": prior}
    assert co.find_onoff_files(tmp_path, as_of=NOW) == {"DEN": current}


def test_prior_file_follows_the_season_token_not_the_export_date(tmp_path):
    folder = tmp_path / "Current_Matchups/CLEANING_THE_GLASS/DEN/CLEANINGdaGLASS"
    folder.mkdir(parents=True)
    newer_old = folder / "SEASON2024_ONOFF_12_05_2026.json"
    older_new = folder / "SEASON2025_ONOFF_12_04_2026.json"
    body = json.dumps(_prior_doc())
    newer_old.write_text(body, encoding="utf-8")
    older_new.write_text(body, encoding="utf-8")
    _write(tmp_path, _doc())

    assert co.find_prior_onoff_files(tmp_path) == {"DEN": older_new}
    team = co.slate_receipt(
        tmp_path, {"DEN": [_note("Jamal Murray")]}, now=NOW, fresh_hours=36
    )["teams"]["DEN"]
    assert team["prior_file"] == older_new.name


def test_the_newer_export_wins_within_one_season_token(tmp_path):
    folder = tmp_path / "TEAMS/DEN/CLEANINGdaGLASS"
    folder.mkdir(parents=True)
    older = folder / "SEASON2025_ONOFF_11_01_2026.json"
    newer = folder / "SEASON2025_ONOFF_12_04_2026.json"
    body = json.dumps(_prior_doc())
    older.write_text(body, encoding="utf-8")
    newer.write_text(body, encoding="utf-8")

    assert co.find_prior_onoff_files(tmp_path)["DEN"] == newer


def test_a_current_file_dated_outside_the_season_counts_as_no_file(tmp_path):
    path = _write(tmp_path, _doc())
    path.rename(path.with_name("ONOFF_03_24_2026.json"))

    assert co.find_onoff_files(tmp_path, as_of=NOW) == {}
    den = co.slate_receipt(
        tmp_path, {"DEN": [_note("Jamal Murray")]}, now=NOW, fresh_hours=36
    )["teams"]["DEN"]
    assert den["net_rating_change"] is None and "no on/off file" in den["reason"]


def test_the_slate_clock_decides_which_season_a_current_file_belongs_to(tmp_path):
    _write(tmp_path, _doc())  # 2026-12-01 is next season when the slate is still March
    march = datetime(2026, 3, 24, 18, 0, tzinfo=UTC)

    den = co.slate_receipt(
        tmp_path,
        {"DEN": [_note("Jamal Murray", reported=march - timedelta(hours=3))]},
        now=march,
        fresh_hours=36,
    )["teams"]["DEN"]
    assert den["net_rating_change"] is None and "no on/off file" in den["reason"]
    assert co.find_onoff_files(tmp_path, as_of=march) == {}


def test_injury_impact_uses_the_prior_rows_when_given(tmp_path):
    rows = co.load_onoff(_write(tmp_path, _doc()), team_id=8)
    prior = co.load_onoff(_write_prior(tmp_path), team_id=8)
    note = [_note("Jamal Murray")]

    without = co.injury_impact(rows, note, now=NOW, fresh_hours=36)
    with_prior = co.injury_impact(rows, note, now=NOW, fresh_hours=36, prior_rows=prior)

    assert with_prior.net_rating_change < without.net_rating_change  # losing him costs more
    assert with_prior.players[0].prior_minutes == 2646
    assert without.players[0].prior_minutes == 0


def test_a_player_missing_from_the_prior_falls_back_to_the_current_shrink(tmp_path):
    rows = co.load_onoff(_write(tmp_path, _doc()), team_id=8)
    prior = co.load_onoff(_write_prior(tmp_path, _prior_doc(rows=[
        {"Player": "Nikola Jokić", "MIN": 2262, "Diff #": 16.3},
    ])), team_id=8)

    base = co.injury_impact(rows, [_note("Jamal Murray")], now=NOW, fresh_hours=36)
    mixed = co.injury_impact(
        rows, [_note("Jamal Murray")], now=NOW, fresh_hours=36, prior_rows=prior
    )

    assert mixed.net_rating_change == pytest.approx(base.net_rating_change)


def test_receipt_names_the_prior_file_and_survives_a_rejected_one(tmp_path):
    _write(tmp_path, _doc())
    _write_prior(tmp_path)
    notes = {"DEN": [_note("Jamal Murray")]}

    with_prior = co.slate_receipt(tmp_path, notes, now=NOW, fresh_hours=36)["teams"]["DEN"]
    assert with_prior["prior_file"] == "SEASON2025_ONOFF_12_04_2026.json"

    bad = _prior_doc()
    for row in bad["season_views"]["regular_season"]["four_factors"]:
        row["ctg_source_url"] = "https://cleaningtheglass.com/stats/team/28/onoff?season=2025"
    _write_prior(tmp_path, bad)
    fallback = co.slate_receipt(tmp_path, notes, now=NOW, fresh_hours=36)["teams"]["DEN"]
    assert fallback["prior_file"] is None and fallback["net_rating_change"] < 0
