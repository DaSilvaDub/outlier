"""CTG Game Summary emails: parsing, store, ESPN join, spread export, hub sync."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from outlier_nba.ingest import ctg_summary as cs
from outlier_nba.ingest.espn import GameRow
from outlier_nba.market import closing

FIX = Path(__file__).parent / "fixtures" / "ctg_summary"
DEC6 = FIX / "game_summary_2026-12-06.txt"
FEB2 = FIX / "game_summary_2026-02-02.txt"


def _dec6() -> cs.SummaryEmail:
    return cs.parse_summary(DEC6.read_text(encoding="utf-8"))


def _game(email: cs.SummaryEmail, away: str, home: str) -> cs.SummaryGame:
    return next(g for g in email.games if (g.away, g.home) == (away, home))


def _espn(game_id: str, home: str, away: str, hp: int, ap: int, day: str, neutral=False) -> GameRow:
    return GameRow(
        game_id=game_id, season="2026-27", season_type=2,
        start_utc=datetime.fromisoformat(day).replace(tzinfo=UTC), home=home, away=away,
        home_pts=hp, away_pts=ap, periods=4, ot_periods=0, neutral=neutral, attendance=None,
        note="",
    )  # fmt: skip


# --------------------------------------------------------------------------- parsing


def test_dec6_games_and_spreads() -> None:
    email = _dec6()
    assert email.game_date == date(2026, 12, 6)
    assert email.received_utc == datetime(2026, 12, 7, 11, 0, 4, tzinfo=UTC)
    assert len(email.games) == 7
    assert email.unparsed_lines == ()
    assert all(not g.suspect for g in email.games)
    g = _game(email, "ORL", "CLE")
    assert (g.away_pts, g.home_pts, g.ctg_game_id, g.section) == (118, 105, "284312614", "upset")
    assert (g.fav, g.fav_by, g.fav_won, g.fav_margin) == ("CLE", 1.5, False, -13)
    assert g.ats_error == -14.5
    assert g.records == {"ORL": (11, 10), "CLE": (10, 13)}
    assert g.garbage_sec == 71
    uta = _game(email, "MIL", "UTA")
    assert (uta.section, uta.fav_won, uta.fav_margin, uta.garbage_sec) == (
        "favored_win",
        True,
        27,
        152,
    )
    assert _game(email, "SAC", "DEN").garbage_sec is None  # no line: unknown, not zero


def test_dec6_players() -> None:
    email = _dec6()
    by_key = {p.key: p for g in email.games for p in g.players}
    wagner = by_key["franz wagner"]
    assert (wagner.direction, wagner.pts, wagner.fg2m, wagner.fg2a, wagner.fg3a) == (
        "better",
        37,
        12,
        17,
        4,
    )
    assert (wagner.ftm, wagner.fta, wagner.minutes, wagner.stl, wagner.blk) == (7, 8, 37, 1, 1)
    vucevic = by_key["nikola vucevic"]
    assert vucevic.low_minutes and not vucevic.high_minutes
    assert vucevic.flags == "much lower minutes than average"
    assert by_key["miles mcbride"].fouls == 5
    assert by_key["terrence shannon"].name == "Terrence Shannon Jr."
    assert "nahshon hyland" in by_key
    assert by_key["tre johnson"].fg3m == 0 and by_key["tre johnson"].fg3a == 3
    assert by_key["jose alvarado"].fta == 0  # a category that was not attempted is not listed


def test_feb2_has_no_garbage_time_and_no_flags_on_most() -> None:
    email = cs.parse_summary(FEB2.read_text(encoding="utf-8"))
    assert email.game_date == date(2026, 2, 2)
    assert len(email.games) == 4
    assert email.unparsed_lines == ()
    phi = _game(email, "PHI", "LAC")
    assert phi.garbage_sec == 197 and phi.fav == "PHI" and phi.ats_error == 13.5
    assert _game(email, "HOU", "IND").garbage_sec is None
    jackson = next(p for g in email.games for p in g.players if p.key == "jaren jackson")
    assert (jackson.ftm, jackson.fta, jackson.fg2m, jackson.fg2a) == (11, 11, 5, 11)
    sexton = next(p for g in email.games for p in g.players if p.key == "collin sexton")
    assert sexton.low_minutes and sexton.direction == "worse"


def test_plain_text_variant_without_markdown_still_parses() -> None:
    """Gmail's plain body may drop the ``[..](..)`` link markup and ``*`` headings."""
    text = DEC6.read_text(encoding="utf-8")
    text = text.replace(
        "[ORL 118 @ CLE 105](https://cleaningtheglass.com/stats/game_detail?game=284312614)",
        "ORL 118 @ CLE 105 <https://cleaningtheglass.com/stats/game_detail?game=284312614>",
    )
    text = text.replace("*Upsets*", "Upsets").replace(
        "*Wins by Favored Teams*", "Wins by Favored Teams"
    )
    email = cs.parse_summary(text)
    assert len(email.games) == 7
    assert _game(email, "ORL", "CLE").ctg_game_id == "284312614"
    assert email.unparsed_lines == ()


def test_game_id_on_its_own_line_is_kept() -> None:
    text = DEC6.read_text(encoding="utf-8").replace(
        "[ORL 118 @ CLE 105](https://cleaningtheglass.com/stats/game_detail?game=284312614)",
        "ORL 118 @ CLE 105\nhttps://cleaningtheglass.com/stats/game_detail?game=284312614",
    )
    assert _game(cs.parse_summary(text), "ORL", "CLE").ctg_game_id == "284312614"


APPS = FIX / "appsscript_2026-12-06.txt"  # real Apps Script output: wrapped at ~78 columns
APPS_SMALL = FIX / "appsscript_2025-06-08.txt"


def _shape(email: cs.SummaryEmail) -> list[tuple]:
    return [
        (g.away, g.home, g.away_pts, g.home_pts, g.ctg_game_id, g.section, g.fav, g.fav_by,
         g.garbage_sec, g.records,
         [(p.key, p.team, p.direction, p.pts, p.minutes, p.fouls, p.low_minutes) for p in g.players])
        for g in email.games
    ]  # fmt: skip


def test_real_wrapped_apps_script_text_parses_exactly_like_the_unwrapped_text() -> None:
    wrapped = cs.parse_summary(APPS.read_text(encoding="utf-8"))
    assert wrapped.unparsed_lines == ()
    assert _shape(wrapped) == _shape(_dec6())


def test_a_player_line_wrapped_mid_stat_is_rejoined() -> None:
    email = cs.parse_summary(APPS_SMALL.read_text(encoding="utf-8"))
    (game,) = email.games
    assert (game.away, game.home, game.fav, game.garbage_sec) == ("IND", "OKC", "OKC", 162)
    (caruso,) = game.players  # "... 1 tov " / "in 26 min" was two physical lines
    assert (caruso.key, caruso.pts, caruso.minutes) == ("alex caruso", 20, 26)
    assert email.unparsed_lines == ()


def test_overtime_game_headers_parse_and_are_not_suspect() -> None:
    email = cs.parse_summary((FIX / "appsscript_ot.txt").read_text(encoding="utf-8"))
    sas = _game(email, "SAS", "NOP")  # header reads "SAS 120 @ NOP 116 (OT)"
    assert (sas.away_pts, sas.home_pts) == (120, 116)
    assert not sas.suspect
    assert any(p.key == "victor wembanyama" for p in sas.players)
    assert email.unparsed_lines == ()


def test_unwrap_never_joins_across_a_blank_line() -> None:
    assert cs._unwrap("a b \nc d\n\ne f \n\ng") == "a b c d\n\ne f \n\ng"


def test_inconsistent_numbers_are_flagged_not_trusted() -> None:
    text = DEC6.read_text(encoding="utf-8").replace("lost by 13 (14.5", "lost by 12 (13.5")
    game = _game(cs.parse_summary(text), "ORL", "CLE")
    assert "score_margin_mismatch" in game.suspect


def test_unrecognised_line_is_reported() -> None:
    text = DEC6.read_text(encoding="utf-8").replace(
        "ORL is now 11-10, CLE is now 10-13",
        "ORL is now 11-10, CLE is now 10-13\nSomething new CTG added",
    )
    assert "Something new CTG added" in cs.parse_summary(text).unparsed_lines


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("ben@sm.cleaningtheglass.com", "someone@example.com"),
        ("Date: 2026-12-07T11:00:04Z", "Date: 2026-12-07T11:00:04"),  # no timezone
        ("Date: 2026-12-07T11:00:04Z", "Date: 2026-12-05T11:00:04Z"),  # before the games
        ("Game Summary: 12/6/26", "Weekly digest"),
    ],
)
def test_bad_headers_reject_the_file(old: str, new: str) -> None:
    with pytest.raises(cs.SummaryParseError):
        cs.parse_summary(DEC6.read_text(encoding="utf-8").replace(old, new, 1))


def test_body_without_games_is_rejected() -> None:
    head = DEC6.read_text(encoding="utf-8").split("\n\n", 1)[0]
    with pytest.raises(cs.SummaryParseError):
        cs.parse_summary(head + "\n\nNothing to see here.\n")


# --------------------------------------------------------------------------- store


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    cs.ensure_summary_schema(conn)
    return conn


def test_import_is_idempotent_and_reads_are_as_of_safe() -> None:
    conn, email = _conn(), _dec6()
    assert cs.import_summary(conn, email) is True
    assert cs.import_summary(conn, email) is False
    assert conn.execute("SELECT COUNT(*) FROM cts_game").fetchone()[0] == 7
    assert conn.execute("SELECT COUNT(*) FROM cts_player").fetchone()[0] == len(
        [p for g in email.games for p in g.players]
    )
    before = datetime(2026, 12, 7, 10, 59, tzinfo=UTC)
    assert cs.games_asof(conn, before) == []  # the email had not arrived yet
    after = cs.games_asof(conn, datetime(2026, 12, 7, 11, 1, tzinfo=UTC))
    assert len(after) == 7
    with pytest.raises(ValueError):
        cs.games_asof(conn, datetime(2026, 12, 7, 12, 0))


def test_a_resent_email_supersedes_the_earlier_version_only_after_it_arrives() -> None:
    conn = _conn()
    text = DEC6.read_text(encoding="utf-8")
    cs.import_summary(conn, cs.parse_summary(text))
    fixed = (
        text.replace("Date: 2026-12-07T11:00:04Z", "Date: 2026-12-07T15:00:00Z")
        .replace("CLE was favored by 1.5", "CLE was favored by 2.5")
        .replace("(14.5 point difference)", "(15.5 point difference)")
    )
    cs.import_summary(conn, cs.parse_summary(fixed))
    early = {
        (g.away, g.home): g for g in cs.games_asof(conn, datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    }
    late = {
        (g.away, g.home): g for g in cs.games_asof(conn, datetime(2026, 12, 7, 16, 0, tzinfo=UTC))
    }
    assert early[("ORL", "CLE")].fav_by == 1.5
    assert late[("ORL", "CLE")].fav_by == 2.5
    assert len(late) == 7


# --------------------------------------------------------------------------- ESPN join


def _stored() -> list[cs.StoredGame]:
    conn = _conn()
    cs.import_summary(conn, _dec6())
    return cs.games_asof(conn, datetime(2026, 12, 8, tzinfo=UTC))


def test_match_uses_espn_orientation_and_signs_the_spread() -> None:
    espn = [
        _espn("g1", "CLE", "ORL", 105, 118, "2026-12-07T00:00:00"),  # CLE favoured at home
        _espn("g2", "UTA", "MIL", 136, 109, "2026-12-07T02:00:00"),
        _espn("g9", "BOS", "MIA", 100, 90, "2026-12-07T00:00:00"),  # not in the email
    ]
    result = cs.match_to_espn(_stored(), espn)
    by_id = {m.game_id: m for m in result.matched}
    assert by_id["g1"].spread_home == -1.5
    assert by_id["g2"].spread_home == -2.5
    assert by_id["g1"].day == date(2026, 12, 6)
    assert result.counts["matched"] == 2
    assert result.counts["no_espn_game"] == 5
    assert result.espn_not_in_email == 1


def test_match_swapped_orientation_on_a_neutral_floor_follows_espn() -> None:
    espn = [_espn("n1", "ORL", "CLE", 118, 105, "2026-12-07T00:00:00", neutral=True)]
    (m,) = cs.match_to_espn(_stored(), espn).matched
    assert (m.home, m.away) == ("ORL", "CLE")
    assert m.spread_home == 1.5  # CLE (now the away side) was the favourite


def test_a_score_disagreement_is_never_matched() -> None:
    espn = [_espn("g1", "CLE", "ORL", 105, 119, "2026-12-07T00:00:00")]
    result = cs.match_to_espn(_stored(), espn)
    assert result.matched == () and result.counts["score_disagrees"] == 1


def test_spread_csv_roundtrip_and_closing_loader_ignores_it(tmp_path: Path) -> None:
    espn = [_espn("g1", "CLE", "ORL", 105, 118, "2026-12-07T00:00:00")]
    result = cs.match_to_espn(_stored(), espn)
    out = tmp_path / "ctg_spreads.csv"
    assert cs.write_spread_csv(out, result.matched) == 1
    assert cs.spread_lines_from_csv(out) == {"g1": -1.5}
    assert closing.lines_from_csv(out) == {}  # no moneylines: never invented


def test_suspect_rows_are_not_exported(tmp_path: Path) -> None:
    text = DEC6.read_text(encoding="utf-8").replace("lost by 13 (14.5", "lost by 12 (13.5")
    conn = _conn()
    cs.import_summary(conn, cs.parse_summary(text))
    stored = cs.games_asof(conn, datetime(2026, 12, 8, tzinfo=UTC))
    espn = [_espn("g1", "CLE", "ORL", 105, 118, "2026-12-07T00:00:00")]
    result = cs.match_to_espn(stored, espn)
    assert cs.write_spread_csv(tmp_path / "x.csv", result.matched) == 0


# --------------------------------------------------------------------------- hub sync


def test_sync_from_hub_reports_imports_rejects_and_staleness(tmp_path: Path) -> None:
    folder = tmp_path / cs.SUMMARY_DIR
    folder.mkdir()
    (folder / "a.txt").write_text(DEC6.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "b.txt").write_text(FEB2.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "junk.txt").write_text("not an email", encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    report = cs.sync_from_hub(conn, tmp_path, now=now)
    assert report.counts == {"imported": 2, "rejected": 1}
    assert report.rejected[0]["file"] == "junk.txt"
    assert report.newest_received_utc == datetime(2026, 12, 7, 11, 0, 4, tzinfo=UTC)
    age = cs.newest_age(report, now)
    assert age is not None and 24 < age.total_seconds() / 3600 < 26
    again = cs.sync_from_hub(conn, tmp_path, now=now)
    assert again.counts == {"already_imported": 2, "rejected": 1}


def test_a_file_the_store_rejects_does_not_abort_the_sync(tmp_path: Path) -> None:
    """One email that breaks a store constraint must not cost every later file.

    Two games with the same team pair in one file hit the ``cts_game`` primary key. The email
    is rolled back and reported like a parse rejection; the files after it still import.
    """
    folder = tmp_path / cs.SUMMARY_DIR
    folder.mkdir()
    head = (
        "Message-Id: dup\nDate: 2026-12-07T11:00:04Z\n"
        "From: Cleaning the Glass <ben@sm.cleaningtheglass.com>\n"
        "Subject: Game Summary: 12/6/26\n\n"
    )
    game = "ORL 118 @ CLE 105\nCLE was favored by 1.5 but lost by 13 (14.5 point difference)\n"
    (folder / "a_dup.txt").write_text(f"{head}*Upsets*\n\n{game}\n{game}", encoding="utf-8")
    (folder / "z_good.txt").write_text(FEB2.read_text(encoding="utf-8"), encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    report = cs.sync_from_hub(conn, tmp_path, now=datetime(2026, 12, 8, 12, 0, tzinfo=UTC))
    assert report.counts == {"rejected": 1, "imported": 1}
    assert report.rejected[0]["file"] == "a_dup.txt"
    # The rejected email left nothing behind, and the later file is fully stored.
    stored = cs.games_asof(conn, datetime(2026, 12, 8, 12, 0, tzinfo=UTC))
    assert {(g.away, g.home) for g in stored} == {
        ("MIN", "MEM"), ("PHI", "LAC"), ("HOU", "IND"), ("NOP", "CHA"),
    }  # fmt: skip
    assert conn.execute("SELECT COUNT(*) FROM cts_email").fetchone()[0] == 1


# --- CLI wiring -------------------------------------------------------------
# The four ``ctg-summary-*`` subcommands reach their handlers through a name
# table consumed by ``getattr(ctg_summary_cli, ...)`` in ``outlier_nba.cli``,
# so a renamed handler or a mistyped table entry is an AttributeError that only
# shows up when an operator runs the command. Everything else in this file
# calls the handlers directly and would not notice.

SUMMARY_HANDLERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("ctg-summary-sync", "run_summary_sync", ()),
    ("ctg-summary-closing", "run_summary_closing", ("--out", "OUT")),
    ("ctg-summary-minutes", "run_summary_minutes", ()),
    ("ctg-summary-blowout", "run_summary_blowout", ("--drop-null-garbage",)),
)


@pytest.mark.parametrize(("command", "handler", "extra"), SUMMARY_HANDLERS)
def test_subcommand_dispatches_to_its_own_handler(
    monkeypatch, tmp_path: Path, command: str, handler: str, extra: tuple[str, ...]
) -> None:
    from outlier_nba import cli, ctg_summary_cli

    called: list[tuple[str, Any]] = []

    def recorder(name: str) -> Any:
        def handle(args: Any) -> int:
            called.append((name, args))
            return 0

        return handle

    for name in (h for _, h, _ in SUMMARY_HANDLERS):
        assert hasattr(ctg_summary_cli, name), f"{name} is missing from ctg_summary_cli"
        monkeypatch.setattr(ctg_summary_cli, name, recorder(name))

    store = tmp_path / "s.sqlite3"
    argv = [command, "--store", str(store)]
    argv += [str(tmp_path / "spreads.csv") if a == "OUT" else a for a in extra]

    assert cli.main(argv) == 0

    # Exactly one handler ran, and it is this subcommand's own.
    assert [name for name, _ in called] == [handler]
    args = called[0][1]
    assert args.command == command
    assert args.store == store
    if command == "ctg-summary-closing":
        assert args.out == tmp_path / "spreads.csv"
    if command == "ctg-summary-blowout":
        assert args.drop_null_garbage is True


def test_sync_subcommand_end_to_end_through_the_parser(tmp_path: Path, capsys) -> None:
    """The real handler, reached through argparse: the namespace it reads is the one it gets."""
    from outlier_nba import cli

    hub = tmp_path / "hub"
    (hub / cs.SUMMARY_DIR).mkdir(parents=True)
    (hub / cs.SUMMARY_DIR / "dec6.txt").write_text(
        DEC6.read_text(encoding="utf-8"), encoding="utf-8"
    )
    store = tmp_path / "cache" / "ctg_summary.sqlite3"

    assert cli.main(["ctg-summary-sync", "--nba-root", str(hub), "--store", str(store)]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {"imported": 1}
    assert payload["store"] == str(store)
    conn = sqlite3.connect(store)
    try:
        assert conn.execute("SELECT COUNT(*) FROM cts_email").fetchone()[0] == 1
    finally:
        conn.close()


def test_sync_subcommand_refuses_a_store_inside_the_repository(tmp_path: Path, capsys) -> None:
    from outlier_nba import cli, ctg_summary_cli

    hub = tmp_path / "hub"
    (hub / cs.SUMMARY_DIR).mkdir(parents=True)
    inside = Path(ctg_summary_cli.__file__).resolve().parents[1] / "ctg_summary.sqlite3"

    code = cli.main(["ctg-summary-sync", "--nba-root", str(hub), "--store", str(inside)])

    assert code == ctg_summary_cli.EXIT_REFUSED
    assert "inside the repository" in capsys.readouterr().out
    assert not inside.exists()
