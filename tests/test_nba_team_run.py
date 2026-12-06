"""Shadow team run end to end on fixtures: nothing live, nothing paid, nothing actionable."""

from __future__ import annotations

import csv
import io
import json
from datetime import timedelta
from pathlib import Path

import pytest

from outlier_nba import team_run
from outlier_nba.ratings.model import TeamParams
from outlier_nba.sim.engine import SimInputError
from outlier_nba.track import promotion
from tests import nba_fixtures as fx
from tests.nba_synth import synth_history

NOW = fx.STARTED_TIP + timedelta(minutes=30)  # 17:30Z on 2026-10-21, before the 23:30Z tip
PARAMS = TeamParams(lam=20.0, tau=1e6, carry=0.5)


@pytest.fixture(scope="module")
def games():
    return synth_history()


@pytest.fixture
def promo(tmp_path: Path) -> Path:
    path = tmp_path / "promo.json"
    promotion.initialize(path)
    return path


def _receipt(**kw):
    """A refresh receipt from the evening of 2026-10-20 that saw no 2026-27 final yet."""
    base = {
        "fetched_at": "2026-10-21T12:00:00+00:00",
        "covered_days": ["20261017", "20261018", "20261019", "20261020", "20261021"],
        "final_games_by_season": {},
    }
    return {**base, **kw}


def _run(tmp_path, games, promo, **kw):
    kw.setdefault("feed_receipt_loader", lambda: None)
    client = kw.pop("client", None) or fx.FakeClient()
    return team_run.run_team_shadow(
        client,
        games_loader=lambda: games,
        nba_dir=tmp_path / "nba",
        clock=fx.clock_at(NOW),
        params=PARAMS,
        n_draws=2000,
        promotion_path=promo,
        **kw,
    )


def _rows(tmp_path: Path, result) -> list[dict[str, str]]:
    path = tmp_path / "nba" / "runs" / result.run_id / "team_shadow.csv"
    return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))


def test_shadow_run_prices_every_team_market_and_stays_shadow(tmp_path, games, promo) -> None:
    result = _run(tmp_path, games, promo)
    assert result.exit_code == 0, result.withheld_reason
    rows = _rows(tmp_path, result)
    assert {r["market"] for r in rows} >= {"ML", "SPREAD", "TOTAL"}
    assert all(
        r["board"] == "SHADOW" and r["units"] == "0" and r["actionable"] == "false" for r in rows
    )
    priced = [r for r in rows if r["model_prob"]]
    assert len(priced) >= len(rows) * 0.8
    for r in priced:
        assert 0.0 < float(r["model_prob"]) < 1.0
        w, p, loss = float(r["model_win"]), float(r["model_push"]), float(r["model_loss"])
        assert w + p + loss == pytest.approx(1.0, abs=1e-5)


def test_model_weight_zero_means_final_equals_market(tmp_path, games, promo) -> None:
    rows = _rows(tmp_path, _run(tmp_path, games, promo))
    both = [r for r in rows if r["market_prob"] and r["final_prob"]]
    assert both
    for r in both:
        assert float(r["model_weight"]) == 0.0
        assert r["final_prob"] == r["market_prob"]


class _OneSidedClient(fx.FakeClient):
    """Adds an OVER-only alternate total: nothing to devig against."""

    def fetch_event_markets(self, event_id: str, market_type: str):
        out = super().fetch_event_markets(event_id, market_type)
        if event_id == fx.EV1 and market_type == "GAMELINE":
            alt = fx._market(
                fx.EV1, "m-alt-total", "GAMELINE", "TOTAL",
                [fx._game_outcome("o-alt-over-240", "OVER", 240.5, {"DRAFTKINGS": +400})],
            )  # fmt: skip
            out["markets"] = [*out["markets"], alt]
        return out


def test_row_with_no_market_probability_has_no_final_probability(tmp_path, games, promo) -> None:
    result = team_run.run_team_shadow(
        _OneSidedClient(), games_loader=lambda: games, nba_dir=tmp_path / "nba",
        clock=fx.clock_at(NOW), params=PARAMS, n_draws=2000, promotion_path=promo,
    )  # fmt: skip
    rows = _rows(tmp_path, result)
    missing = [r for r in rows if r["outcome_id"] == "o-alt-over-240"]
    assert len(missing) == 1
    r = missing[0]
    assert r["model_prob"] != ""  # the model can price it; the market cannot anchor it
    assert r["final_prob"] == "" and "MISSING_MARKET_PROB" in r["flags"]
    assert r["edge_final"] == "" and r["units"] == "0"


def _rec(team):
    from outlier_nba.ingest.outlier import OutcomeRecord

    tip = fx.TIP1
    return OutcomeRecord(
        "TEAM", "e", "m", "o", "TEAM_TOTAL", "OVER", 112.5, (), tip, "NYK", "BOS", team=team
    )


def test_team_total_side_is_mapped_to_the_right_team() -> None:
    assert team_run._side_for_team(_rec("BOS")) == "HOME"
    assert team_run._side_for_team(_rec("NYK")) == "AWAY"
    assert team_run._side_for_team(_rec("Boston Celtics")) == "HOME"
    assert team_run._side_for_team(_rec("MIA")) is None
    assert team_run._side_for_team(_rec(None)) is None


def test_team_total_rows_are_priced_for_the_quoted_team(tmp_path, games, promo) -> None:
    rows = _rows(tmp_path, _run(tmp_path, games, promo))
    tt = [r for r in rows if r["market"] == "TEAM_TOTAL"]
    assert tt and all(r["team"] == "BOS" and r["model_prob"] for r in tt)
    over = next(r for r in tt if r["side"] == "OVER")
    under = next(r for r in tt if r["side"] == "UNDER")
    assert float(over["model_win"]) + float(under["model_win"]) + float(over["model_push"]) == (
        pytest.approx(1.0, abs=1e-5)
    )


def test_ledger_and_published_pointer_untouched(tmp_path, games, promo) -> None:
    result = _run(tmp_path, games, promo)
    assert not (tmp_path / "ledger.sqlite3").exists()
    manifest = json.loads(
        (tmp_path / "nba" / "runs" / result.run_id / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["context"]["mode"] in ("live", "fixture")


def _stale_in_season(games):
    """The 2026-27 season has started but its newest result is 11+ days old."""
    return [g for g in games if g.season != "2026-27" or g.start_utc.day <= 9]


def test_stale_in_season_results_withhold_publication(tmp_path, games, promo) -> None:
    result = _run(tmp_path, _stale_in_season(games), promo)
    assert result.exit_code == 3 and not result.published
    assert "team_state" in (result.withheld_reason or "")


def test_season_opener_runs_on_last_seasons_final_ratings(tmp_path, games, promo) -> None:
    opener = [g for g in games if g.season != "2026-27"]  # no result from this season yet
    result = _run(tmp_path, opener, promo, feed_receipt_loader=_receipt)
    assert result.exit_code == 0, result.withheld_reason
    state = json.loads(
        (tmp_path / "nba" / "runs" / result.run_id / "team_model_state.json").read_text("utf-8")
    )
    assert state["prior_only_season_opener"] is True


def test_prior_only_state_is_refused_once_the_opening_window_has_passed(games) -> None:
    opener = [g for g in games if g.season != "2026-27"]
    with pytest.raises(team_run.TeamStateError, match="refresh the store"):
        team_run.compute_team_state(opener, "2026-12-15", PARAMS, "given", feed_receipt=_receipt())
    ok = team_run.compute_team_state(opener, "2026-10-21", PARAMS, "given", feed_receipt=_receipt())
    assert ok.prior_only


def test_opener_verified_uses_the_eastern_date_of_fetched_at() -> None:
    """21:30 ET is the next UTC date; covered_days are still the Eastern slate day."""
    base = {
        "covered_days": ["20261017", "20261018", "20261019", "20261020", "20261021"],
        "final_games_by_season": {"2026-27": 0},
    }
    late_evening = {**base, "fetched_at": "2026-10-22T01:30:00+00:00"}  # 21:30 ET 2026-10-21
    afternoon = {**base, "fetched_at": "2026-10-21T16:00:00+00:00"}
    assert team_run.opener_verified(late_evening, "2026-10-21", "2026-27") is True
    assert team_run.opener_verified(afternoon, "2026-10-21", "2026-27") is True


def test_season_opener_without_a_verifying_refresh_fails_closed(games) -> None:
    opener = [g for g in games if g.season != "2026-27"]
    bad_receipts = [
        None,
        {},
        _receipt(fetched_at="2026-10-15T12:00:00+00:00"),  # refresh is days old
        _receipt(fetched_at="garbage"),
        _receipt(covered_days=["20261001"]),  # never looked at the previous day
        _receipt(final_games_by_season={"2026-27": 4}),  # the season has games the store lacks
    ]
    for receipt in bad_receipts:
        with pytest.raises(team_run.TeamStateError, match="verified refresh"):
            team_run.compute_team_state(opener, "2026-10-21", PARAMS, "given", feed_receipt=receipt)


def test_a_stopped_feed_after_the_season_began_cannot_pass_as_an_opener(tmp_path, games, promo):
    """Store has no 2026-27 results, but the refresh says 2026-27 games were played."""
    opener = [g for g in games if g.season != "2026-27"]
    stalled = _receipt(final_games_by_season={"2026-27": 12})
    result = _run(tmp_path, opener, promo, feed_receipt_loader=lambda: stalled)
    assert result.exit_code == 3 and "team_state" in (result.withheld_reason or "")


def test_strict_boolean_parsing() -> None:
    for value, want in [
        (True, True), (False, False), (1, True), (0, False), ("true", True), ("False", False),
        (" no ", False), ("Y", True), (2, None), ("maybe", None), ([], None), (None, None),
    ]:  # fmt: skip
        assert team_run.parse_flag(value) is want, value
    assert team_run.event_neutral({"neutralSite": "false"}) is False
    assert team_run.event_neutral({"neutralSite": "true"}) is True
    assert team_run.event_neutral({"neutralSite": "unknown"}) is None
    assert team_run.event_neutral({}) is None
    # an unparseable first key must not hide a later one that does parse
    assert team_run.event_neutral({"neutralSite": "unknown", "neutral_site": False}) is False
    assert team_run.event_neutral({"neutralSite": "unknown", "neutral": True}) is True


def test_string_false_does_not_make_a_game_neutral(tmp_path, games, promo) -> None:
    sched = fx.schedule()
    for ev in sched["events"]:
        ev["neutralSite"] = "false"
    rows = _rows(tmp_path, _run(tmp_path, games, promo, client=fx.FakeClient(sched=sched)))
    ml = next(r for r in rows if r["market"] == "ML" and r["side"] == "HOME")
    assert "HOME_COURT_ASSUMED" not in ml["flags"]


def test_team_identity_accepts_every_field_the_normalizer_does() -> None:
    assert team_run.side_team({"alias": "BOS"}) == "BOS"
    assert team_run.side_team({"abbr": "NY"}) == "NYK"
    assert team_run.side_team({"abbreviation": "GS"}) == "GSW"
    assert team_run.side_team({"teamName": "Knicks"}) == "NYK"
    assert team_run.side_team({"name": "Celtics"}) == "BOS"
    assert team_run.side_team({"market": "Boston", "name": "Celtics"}) == "BOS"
    assert team_run.side_team({"alias": "???"}) is None
    assert team_run.side_team(None) is None


def test_events_without_an_alias_are_still_simulated(tmp_path, games, promo) -> None:
    sched = fx.schedule()
    for ev in sched["events"]:
        for side in ("home", "away"):
            ev[side] = {"abbr": ev[side]["alias"], "teamId": ev[side]["teamId"]}
    result = _run(tmp_path, games, promo, client=fx.FakeClient(sched=sched))
    assert result.exit_code == 0, result.withheld_reason
    rows = _rows(tmp_path, result)
    assert any(r["model_prob"] for r in rows)


def test_stage_fails_when_no_row_gets_a_model_probability(tmp_path, games, promo, monkeypatch):
    monkeypatch.setattr(
        team_run,
        "simulate_events",
        lambda state, events, *a, **k: ({str(e["eventId"]): None for e in events}, {}),
    )
    result = _run(tmp_path, games, promo)
    assert result.exit_code == 3 and not result.published
    assert "price_team_markets=FAILED" in (result.withheld_reason or "")


def test_stage_is_incomplete_when_some_events_have_no_simulation(
    tmp_path, games, promo, monkeypatch
):
    real = team_run.simulate_events

    def partial(state, events, slate_date, n, seed, records=()):
        draws, neutral = real(state, events, slate_date, n, seed, records)
        draws[fx.EV2] = None  # one of the two open games cannot be modelled
        return draws, neutral

    monkeypatch.setattr(team_run, "simulate_events", partial)
    result = _run(tmp_path, games, promo)
    assert result.exit_code == 3 and not result.published
    assert "price_team_markets=INCOMPLETE" in (result.withheld_reason or "")


def test_neutral_flag_from_the_schedule_removes_home_court(tmp_path, games, promo) -> None:
    def rows_for(flag: bool):
        sched = fx.schedule()
        for ev in sched["events"]:
            if ev["eventId"] == fx.EV1:
                ev["neutralSite"] = flag
        return _rows(
            tmp_path / str(flag),
            team_run.run_team_shadow(
                fx.FakeClient(sched=sched),
                games_loader=lambda: games,
                nba_dir=tmp_path / str(flag) / "nba",
                clock=fx.clock_at(NOW),
                params=PARAMS,
                n_draws=6000,
                promotion_path=promo,
            ),
        )

    home = rows_for(False)
    neutral = rows_for(True)

    def pick(rows):
        return next(
            r
            for r in rows
            if r["event_id"] == fx.EV1 and r["market"] == "ML" and r["side"] == "HOME"
        )

    assert float(pick(neutral)["model_prob"]) < float(pick(home)["model_prob"]) - 0.01
    assert "HOME_COURT_ASSUMED" not in pick(neutral)["flags"]
    assert "HOME_COURT_ASSUMED" not in pick(home)["flags"]


def test_quoted_outcomes_and_fair_ladders_share_one_simulation(tmp_path, games, promo) -> None:
    result = _run(tmp_path, games, promo)
    rows = _rows(tmp_path, result)
    path = tmp_path / "nba" / "runs" / result.run_id / "team_fair_ladders.csv"
    ladder = {
        (r["ladder"], float(r["line"]), r["side"]): float(r["p_win"])
        for r in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8")))
        if r["event_id"] == fx.EV1
    }
    shared = 0
    for r in rows:
        if r["event_id"] == fx.EV1 and r["market"] == "TOTAL" and r["line"]:
            key = ("TOTAL", float(r["line"]), r["side"])
            if key in ladder and float(r["model_push"]) == 0.0:
                assert ladder[key] == pytest.approx(float(r["model_win"]), abs=5e-6)
                shared += 1
    assert shared >= 1


def test_missing_store_withholds_publication(tmp_path, promo) -> None:
    def loader():
        return team_run.load_store_games(tmp_path / "nope.sqlite3")

    result = team_run.run_team_shadow(
        fx.FakeClient(), games_loader=loader, nba_dir=tmp_path / "nba",
        clock=fx.clock_at(NOW), params=PARAMS, n_draws=1000, promotion_path=promo,
    )  # fmt: skip
    assert result.exit_code == 3


def test_a_promoted_family_blends_the_model_in(tmp_path, games, promo) -> None:
    promotion.evaluate(
        {
            "team.ML": promotion.Evidence(
                n_settled=5000, distinct_dates=120, calibration_gap=0.01,
                oos_logloss_beats_market=True, median_clv=0.01, fitted_weight=0.2,
                n_games=900, clv_n=400, clv_dates=60, clv_coverage=0.9,
            )
        },
        promo,
    )  # fmt: skip
    rows = _rows(tmp_path, _run(tmp_path, games, promo))
    ml = [r for r in rows if r["market"] == "ML" and r["model_prob"] and r["market_prob"]]
    assert ml and all(float(r["model_weight"]) == pytest.approx(0.2) for r in ml)
    assert any(r["final_prob"] != r["market_prob"] for r in ml)
    assert all(r["units"] == "0" for r in rows)  # still no stake: sizing is not wired


def test_ladder_file_is_monotone_and_priced_from_the_same_model(tmp_path, games, promo) -> None:
    result = _run(tmp_path, games, promo)
    path = tmp_path / "nba" / "runs" / result.run_id / "team_fair_ladders.csv"
    rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8"))))
    totals = sorted(
        (float(r["line"]), float(r["p_win"]))
        for r in rows
        if r["ladder"] == "TOTAL" and r["side"] == "OVER" and r["event_id"] == fx.EV1
    )
    assert len(totals) == 21
    probs = [p for _l, p in totals]
    assert probs == sorted(probs, reverse=True)


def test_ratings_table_lists_all_thirty_teams(games) -> None:
    state = team_run.compute_team_state([g for g in games], "2026-10-21", PARAMS, "given")
    table = team_run.ratings_rows(state)
    assert len(table) == 30
    assert table[0]["net_per100"] >= table[-1]["net_per100"]


def test_state_for_a_new_season_with_no_games_uses_the_prior_chain(games) -> None:
    prior_only = [g for g in games if g.season != "2026-27"]
    state = team_run.compute_team_state(
        prior_only, "2026-10-01", PARAMS, "given", max_age_days=10_000
    )
    assert state.asof.rating.n_games == 0
    assert abs(float(state.asof.rating.off.sum())) > 0  # carried from the prior season, not zero


def test_only_games_inside_the_horizon_are_priced(tmp_path, games, promo) -> None:
    # NOW is 17:30Z: EV1 tips at 23:30Z (6h away), EV2 at 02:00Z the next day (8.5h away)
    near = _run(tmp_path / "a", games, promo, horizon_hours=7.0)
    rows = _rows(tmp_path / "a", near)
    assert {r["event_id"] for r in rows} == {fx.EV1}
    summary = json.loads(
        (tmp_path / "a" / "nba" / "runs" / near.run_id / "team_run_summary.json").read_text("utf-8")
    )
    assert summary["beyond_horizon"] > 0 and summary["horizon_hours"] == 7.0
    ladder = tmp_path / "a" / "nba" / "runs" / near.run_id / "team_fair_ladders.csv"
    assert {r["event_id"] for r in csv.DictReader(io.StringIO(ladder.read_text("utf-8")))} == {
        fx.EV1
    }
    both = _rows(tmp_path / "b", _run(tmp_path / "b", games, promo))  # default horizon: 36h
    assert {r["event_id"] for r in both} == {fx.EV1, fx.EV2}


def test_nothing_inside_the_horizon_is_an_empty_run_not_a_failure(tmp_path, games, promo) -> None:
    result = _run(tmp_path, games, promo, horizon_hours=1.0)
    assert result.exit_code == 0
    price = next(r for r in result.receipts if r.name == "price_team_markets")
    assert price.status == "EMPTY"


def test_rows_say_whether_the_venue_is_known(tmp_path, games, promo) -> None:
    sched = fx.schedule()
    for ev in sched["events"]:
        if ev["eventId"] == fx.EV1:
            ev["neutralSite"] = False
        elif ev["eventId"] == fx.EV2:
            ev["neutralSite"] = True
    rows = _rows(tmp_path, _run(tmp_path, games, promo, client=fx.FakeClient(sched=sched)))
    venue = {r["event_id"]: r["venue"] for r in rows}
    assert venue == {fx.EV1: "home", fx.EV2: "neutral"}
    plain = _rows(tmp_path / "p", _run(tmp_path / "p", games, promo))
    assert {r["venue"] for r in plain} == {"unknown"}


class _StructlogSignatureLogger:
    """A logger with structlog's real signature: the message is the parameter ``event``.

    ``FilteringBoundLogger`` (the default wrapper class) and ``structlog.stdlib.BoundLogger``
    both declare their level methods as ``def warning(self, event, *args, **kw)``, so a call
    that passes the message positionally *and* ``event=...`` binds ``event`` twice.
    """

    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict]] = []

    def _record(self, level: str, event: str, *args, **kw) -> None:
        self.records.append((level, event, kw))

    def debug(self, event, *args, **kw):
        self._record("debug", event, *args, **kw)

    def info(self, event, *args, **kw):
        self._record("info", event, *args, **kw)

    def warning(self, event, *args, **kw):
        self._record("warning", event, *args, **kw)

    def error(self, event, *args, **kw):
        self._record("error", event, *args, **kw)


def test_an_event_that_cannot_be_simulated_is_logged_and_degraded_not_raised(monkeypatch) -> None:
    """The except clause must survive its own logging call.

    ``event`` is structlog's parameter for the message, so logging the failed event under that
    keyword raises TypeError inside the handler; the pipeline counts a crashing stage as FAILED,
    so one unsimulable game would fail the whole run instead of being flagged MODEL_UNAVAILABLE.
    """
    log = _StructlogSignatureLogger()
    monkeypatch.setattr(team_run, "logger", log)

    def refuse(*args, **kw):
        raise SimInputError("sigma_e is not finite")

    monkeypatch.setattr(team_run, "event_draws", refuse)
    events = fx.schedule()["events"]
    teams = team_run.event_teams(events)
    assert teams, "the fixture schedule must resolve its teams for this to test anything"

    draws, neutral = team_run.simulate_events(None, events, "2026-10-21", 10, 1)

    assert set(draws.values()) == {None} and set(neutral) == set(draws)
    failed = [r for r in log.records if r[1] == "event_sim_failed"]
    assert {r[2]["event_id"] for r in failed} == set(teams)
    assert all("event" not in r[2] for r in failed)  # structlog's own keyword, never reused


def _total(oid: str, side: str, line: float):
    from outlier_nba.ingest.outlier import OutcomeRecord

    return OutcomeRecord(
        "GAME", "e1", "m-total", oid, "TOTAL", side, line, (), fx.TIP1, "NYK", "BOS"
    )


def test_one_main_rung_puts_both_sides_in_the_same_family(promo) -> None:
    """One total ladder, one main rung: both sides share a family.

    OVER 110.5 is a two-way quote at 0.62/0.38. UNDER 108.5 is 0.48 and its over
    was not devigged. Picking the nearest rung per side crowns both of those,
    so the two sides of 110.5 land in team.TOTAL and team.ALT_TOTAL.
    """
    from datetime import UTC, datetime

    from outlier_nba.track.capture import ShadowCapture

    records = [
        _total("over-110.5", "OVER", 110.5),
        _total("under-110.5", "UNDER", 110.5),
        _total("over-108.5", "OVER", 108.5),
        _total("under-108.5", "UNDER", 108.5),
    ]
    probs = {"over-110.5": 0.62, "under-110.5": 0.38, "under-108.5": 0.48}
    capture = ShadowCapture(
        rows=[
            {
                "outcome_id": oid,
                "market_consensus_prob": f"{p:.6f}",
                "price": "",
                "selection": "",
                "book": "",
                "data_quality_flags": "",
            }
            for oid, p in probs.items()
        ]
    )
    rows, _stats = team_run.price_slate(
        None,  # TeamState is unused; the empty draw map leaves the model unpriced
        records,
        capture,
        captured_at=datetime(2026, 11, 15, tzinfo=UTC),
        draws_by_event={},
        neutral_by_event={},
        promotion_path=promo,
    )
    by_line: dict[float, list[dict[str, str]]] = {}
    for row in rows:
        by_line.setdefault(float(row["line"]), []).append(row)

    for line in (108.5, 110.5):
        pair = by_line[line]
        assert {r["side"] for r in pair} == {"OVER", "UNDER"}
        assert len({r["family"] for r in pair}) == 1
        assert len({r["alt_line"] for r in pair}) == 1

    # 108.5 is 0.02 from a coin flip; 110.5 is 0.12. Both of its sides are the main.
    assert {r["family"] for r in by_line[108.5]} == {"team.TOTAL"}
    assert {r["alt_line"] for r in by_line[108.5]} == {"false"}
    assert {r["family"] for r in by_line[110.5]} == {"team.ALT_TOTAL"}
    assert {r["alt_line"] for r in by_line[110.5]} == {"true"}
    assert team_run._main_lines(records, probs) == {"over-108.5", "under-108.5"}


def test_equal_distance_main_rung_is_the_lower_line() -> None:
    """Two rungs the same distance from 50/50: the lower line wins, both sides."""
    records = [
        _total("over-110.5", "OVER", 110.5),
        _total("under-110.5", "UNDER", 110.5),
        _total("over-108.5", "OVER", 108.5),
        _total("under-108.5", "UNDER", 108.5),
    ]
    # 0.625 and 0.375 are equally far from 1/2, and exactly representable.
    probs = {
        "over-110.5": 0.625,
        "under-110.5": 0.375,
        "over-108.5": 0.375,
        "under-108.5": 0.625,
    }
    assert team_run._main_lines(records, probs) == {"over-108.5", "under-108.5"}


def _spread(oid: str, side: str, line: float, team: str):
    from outlier_nba.ingest.outlier import OutcomeRecord

    return OutcomeRecord(
        "GAME", "e1", "m-spread", oid, "SPREAD", side, line, (), fx.TIP1, "NYK", "BOS", team=team
    )


def test_one_spread_rung_puts_both_sides_in_the_same_family(promo) -> None:
    """One spread ladder, one main rung: home -h and away +h share a family.

    HOME -6.5 / AWAY +6.5 is a two-way quote at 0.62/0.38. AWAY +3.5 is 0.48 and
    its home side was not devigged. Grouping on (team, raw signed line) crowns
    HOME -6.5 and AWAY +3.5, so the two sides of 6.5 land in team.SPREAD and
    team.ALT_SPREAD.
    """
    from datetime import UTC, datetime

    from outlier_nba.track.capture import ShadowCapture

    records = [
        _spread("home-6.5", "HOME", -6.5, "BOS"),
        _spread("away-6.5", "AWAY", 6.5, "NYK"),
        _spread("home-3.5", "HOME", -3.5, "BOS"),
        _spread("away-3.5", "AWAY", 3.5, "NYK"),
    ]
    probs = {"home-6.5": 0.62, "away-6.5": 0.38, "away-3.5": 0.48}
    capture = ShadowCapture(
        rows=[
            {
                "outcome_id": oid,
                "market_consensus_prob": f"{p:.6f}",
                "price": "",
                "selection": "",
                "book": "",
                "data_quality_flags": "",
            }
            for oid, p in probs.items()
        ]
    )
    rows, _stats = team_run.price_slate(
        None,  # TeamState is unused; the empty draw map leaves the model unpriced
        records,
        capture,
        captured_at=datetime(2026, 11, 15, tzinfo=UTC),
        draws_by_event={},
        neutral_by_event={},
        promotion_path=promo,
    )
    by_id = {row["outcome_id"]: row for row in rows}
    pair_65 = [by_id["home-6.5"], by_id["away-6.5"]]
    pair_35 = [by_id["home-3.5"], by_id["away-3.5"]]

    for pair in (pair_65, pair_35):
        assert len({r["family"] for r in pair}) == 1
        assert len({r["alt_line"] for r in pair}) == 1

    # 3.5 is 0.02 from a coin flip; 6.5 is 0.12. Both of its sides are the main.
    assert {r["family"] for r in pair_35} == {"team.SPREAD"}
    assert {r["alt_line"] for r in pair_35} == {"false"}
    assert {r["family"] for r in pair_65} == {"team.ALT_SPREAD"}
    assert {r["alt_line"] for r in pair_65} == {"true"}
    assert team_run._main_lines(records, probs) == {"home-3.5", "away-3.5"}


def test_equal_distance_spread_rung_is_the_lower_threshold() -> None:
    """Two spread rungs the same distance from 50/50: the lower home-margin threshold wins.

    Raw signed lines tie the other way: HOME keeps -6.5 and AWAY keeps +3.5, so both
    are marked main and the two sides of neither handicap share a family.
    """
    records = [
        _spread("home-6.5", "HOME", -6.5, "BOS"),
        _spread("away-6.5", "AWAY", 6.5, "NYK"),
        _spread("home-3.5", "HOME", -3.5, "BOS"),
        _spread("away-3.5", "AWAY", 3.5, "NYK"),
    ]
    # 0.625 and 0.375 are equally far from 1/2, and exactly representable.
    probs = {
        "home-6.5": 0.625,
        "away-6.5": 0.375,
        "home-3.5": 0.375,
        "away-3.5": 0.625,
    }
    assert team_run._main_lines(records, probs) == {"home-3.5", "away-3.5"}


def test_equal_distance_home_dog_keeps_the_lower_threshold() -> None:
    """The tie compares the home-margin threshold, not the absolute handicap.

    HOME +6.5 / AWAY -6.5 is threshold -6.5; HOME +3.5 / AWAY -3.5 is -3.5.
    """
    records = [
        _spread("home+6.5", "HOME", 6.5, "BOS"),
        _spread("away-6.5", "AWAY", -6.5, "NYK"),
        _spread("home+3.5", "HOME", 3.5, "BOS"),
        _spread("away-3.5", "AWAY", -3.5, "NYK"),
    ]
    probs = {
        "home+6.5": 0.625,
        "away-6.5": 0.375,
        "home+3.5": 0.375,
        "away-3.5": 0.625,
    }
    assert team_run._main_lines(records, probs) == {"home+6.5", "away-6.5"}


def test_unknown_venue_is_simulated_as_neutral(monkeypatch) -> None:
    """A missing neutral flag is None. bool(None) used to simulate a home court."""
    passed: list[bool] = []

    def capture(state, home, away, slate_date, n, rng, *, neutral=False):
        passed.append(neutral)
        return object()

    monkeypatch.setattr(team_run, "event_draws", capture)
    events = []
    for eid, flag in (("home", False), ("neutral", True), ("unknown", None)):
        ev = dict(fx.schedule()["events"][0])
        ev["eventId"] = eid
        if flag is None:
            ev.pop("neutralSite", None)
        else:
            ev["neutralSite"] = flag
        events.append(ev)

    _draws, neutral = team_run.simulate_events(None, events, "2026-10-21", 10, 1)

    assert neutral["home"] is False and neutral["neutral"] is True and neutral["unknown"] is None
    assert passed == [False, True, True]


def test_unknown_venue_is_not_flagged_home_court_assumed(promo) -> None:
    """HOME_COURT_ASSUMED means the sim used a home court. Unknown is simulated neutral."""
    from datetime import UTC, datetime

    from outlier_nba.track.capture import ShadowCapture

    rec = _total("over-220.5", "OVER", 220.5)
    capture = ShadowCapture(
        rows=[
            {
                "outcome_id": rec.outcome_id,
                "market_consensus_prob": "0.500000",
                "price": "",
                "selection": "",
                "book": "",
                "data_quality_flags": "",
            }
        ]
    )

    def priced(venue: bool | None) -> dict[str, str]:
        rows, _stats = team_run.price_slate(
            None,
            [rec],
            capture,
            captured_at=datetime(2026, 11, 15, tzinfo=UTC),
            draws_by_event={},
            neutral_by_event={"e1": venue},
            promotion_path=promo,
        )
        return rows[0]

    unknown, home, neutral = priced(None), priced(False), priced(True)
    assert unknown["venue"] == "unknown" and "HOME_COURT_ASSUMED" not in unknown["flags"]
    assert home["venue"] == "home" and "HOME_COURT_ASSUMED" not in home["flags"]
    assert neutral["venue"] == "neutral" and "HOME_COURT_ASSUMED" not in neutral["flags"]
