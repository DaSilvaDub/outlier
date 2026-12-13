from datetime import UTC, datetime, timedelta

from outlier_nba.ingest.espn_slate import BookLines, SlateGame
from outlier_nba.ingest.pregame_odds import capture

NOW = datetime(2026, 11, 29, 0, 40, tzinfo=UTC)
TIP = NOW + timedelta(minutes=20)
ESPN = BookLines("DraftKings", -120, 110, -1.5, -110, -110, 225.5, -110, -110)
GAME = SlateGame("espn-id", "CHI", "IND", TIP, "STATUS_SCHEDULED", ESPN, False)


def event(event_id="outlier-id"):
    return {
        "eventId": event_id,
        "scheduledTime": TIP.isoformat(),
        "status": "pregame",
        "away": {"alias": "IND"},
        "home": {"alias": "CHI"},
    }


def market(category, side_lines, *, book="FANDUEL", **fields):
    return {
        "eventId": "outlier-id",
        "marketId": category,
        "isActive": True,
        "proposition": category,
        "propType": "TOTAL" if category == "POINTS" else "STRAIGHT",
        "outcomes": [
            {
                "position": side,
                "line": line,
                "primary": True,
                "outcomeId": category + side,
                "odds": [{"book": book, "american": price, "identifier": {"bookOutcomeId": side}}],
            }
            for side, line, price in side_lines
        ],
        **fields,
    }


class FakeOutlier:
    def __init__(self):
        self.events = [event()]
        self.game_lines = [
            market("MONEYLINE", [("HOME", 0, "-135"), ("AWAY", 0, "+115")]),
            market("SPREAD", [("HOME", -2.5, "-106"), ("AWAY", 2.5, "-114")]),
            market("TOTAL", [("OVER", 230.5, "-110"), ("UNDER", 230.5, "-110")]),
        ]
        self.props = [
            market(
                "POINTS",
                [("OVER", 18.5, "-108"), ("UNDER", 18.5, "-112")],
                player={"playerId": "player", "fullName": "Test Player", "teamId": "ind"},
            ),
        ]
        self.team_props = []
        self.calls = []

    def fetch_schedule(self, league):
        assert league == "NBA"
        return {"events": self.events}

    def fetch_event_markets(self, event_id, kind):
        self.calls.append((event_id, kind))
        markets = {
            "GAMELINE": self.game_lines,
            "TEAM_PROP": self.team_props,
            "PLAYER_PROP": self.props,
        }[kind]
        return {"markets": markets}


def test_outlier_primary_prices_and_prop_receipts():
    client = FakeOutlier()
    partial = market("SPREAD", [("HOME", -1, "-110"), ("AWAY", 1, "-110")], periods=[1])
    client.game_lines.append(partial)
    games, audit = capture([GAME], clock=lambda: NOW, client=client)
    lines = games[0].lines
    assert lines.source == "Outlier" and lines.book == "FanDuel"
    assert lines.sp_home_line == -2.5 and lines.tot_line == 230.5
    assert lines.captured_at == NOW.isoformat()
    assert set(client.calls) == {
        ("outlier-id", "GAMELINE"),
        ("outlier-id", "PLAYER_PROP"),
        ("outlier-id", "TEAM_PROP"),
    }
    row = audit["games"]["espn-id"]
    assert row["PLAYER_PROP"]["price_pairs"][0]["player_id"] == "player"
    assert row["GAMELINE"]["price_pairs"]["SPREAD"][0]["sides"]["HOME"]["quote_timestamp"] is None


def test_book_with_two_full_game_team_totals_is_dropped():
    client = FakeOutlier()
    client.events[0]["home"]["teamId"] = "chi"
    client.events[0]["away"]["teamId"] = "ind"
    client.team_props = [
        market(
            "POINTS",
            [
                ("OVER", 99.5, "-110"),
                ("UNDER", 99.5, "-110"),
                ("OVER", 112.5, "-110"),
                ("UNDER", 112.5, "-110"),
            ],
            book="DRAFTKINGS",
            teamId="chi",
            marketId="dk-home-total",
        ),
        market(
            "POINTS",
            [("OVER", 112.5, "-108"), ("UNDER", 112.5, "-112")],
            book="FANDUEL",
            teamId="chi",
            marketId="fd-home-total",
        ),
    ]
    games, _audit = capture([GAME], clock=lambda: NOW, client=client)
    home = [line for line in games[0].team_totals if line.side == "HOME"]
    assert [(line.book, line.line) for line in home] == [("FanDuel", 112.5)]


def test_falls_back_to_espn_on_mismatched_spread_or_book():
    client = FakeOutlier()
    client.game_lines[1]["outcomes"][1]["line"] = 1.5
    client.game_lines[2]["outcomes"][0]["odds"][0]["book"] = "DRAFTKINGS"
    games, audit = capture([GAME], clock=lambda: NOW, client=client)
    assert games == [GAME]
    row = audit["games"]["espn-id"]
    assert row["selected_source"] == "ESPN"
    assert row["GAMELINE"]["error"] == "no_complete_same_book_board"
    assert row["PLAYER_PROP"]["price_pairs"]


def test_ambiguous_match_or_started_game_does_not_fetch_prices():
    client = FakeOutlier()
    client.events.append(event("another-id"))
    assert (
        capture([GAME], clock=lambda: NOW, client=client)[1]["games"]["espn-id"]["outlier_error"]
        == "ambiguous_schedule_match"
    )
    assert capture([GAME], clock=lambda: TIP, client=client)[1]["games"] == {}
    assert not client.calls


def test_responses_completed_at_tip_are_excluded():
    client = FakeOutlier()
    requests = iter((NOW, TIP, TIP, TIP))
    games, audit = capture([GAME], clock=lambda: next(requests), client=client)
    assert games == [GAME]
    row = audit["games"]["espn-id"]
    assert row["GAMELINE"]["error"] == row["PLAYER_PROP"]["error"] == "capture_at_or_after_tip"


def test_auth_failure_preserves_espn_fallback(monkeypatch):
    def missing_session():
        raise FileNotFoundError

    monkeypatch.setattr("outlier_nba.ingest.pregame_odds._client", missing_session)
    games, audit = capture([GAME], clock=lambda: NOW)
    assert games == [GAME]
    assert audit["outlier_error"] == "FileNotFoundError"


def test_slate_cli_keeps_odds_receipt_when_ratings_refresh_fails(tmp_path, monkeypatch):
    from argparse import Namespace
    import json

    from outlier_nba import cli
    from outlier_nba.ingest import espn_slate, pregame_odds

    calls = []
    out = tmp_path / "reports"

    def fetch_scoreboard(day):
        calls.append("schedule")
        return {}

    def capture_prices(games, *, clock):
        calls.append("odds")
        return games, {"games": {"espn-id": {"selected_source": "Outlier"}}}

    def refresh(args, day):
        calls.append("ratings")
        return 3

    monkeypatch.setattr(cli, "_bundle_root", lambda *_: out)
    monkeypatch.setattr(espn_slate, "fetch_scoreboard", fetch_scoreboard)
    monkeypatch.setattr(espn_slate, "parse_slate", lambda _: ([GAME], []))
    monkeypatch.setattr(pregame_odds, "capture", capture_prices)
    monkeypatch.setattr(cli, "_refresh_store", refresh)
    args = Namespace(date="2026-11-28", draws=50000, out_dir=out, no_refresh=False)
    assert cli.run_slate_cmd(args) == 3
    assert calls == ["schedule", "odds", "ratings"]
    (receipt,) = out.glob("market_prices_*.json")
    assert json.loads(receipt.read_text())["games"]["espn-id"]["selected_source"] == "Outlier"
