"""Cleaning the Glass daily "Game Summary" emails: parse, store, reconcile to ESPN, export spreads.

CTG emails subscribers a recap of last night's NBA games (~06:00 ET). Per game it gives the final
score, the favourite and its closing spread, both records, the garbage-time minutes CTG filtered
out, and the players whose box score was far better or worse than their norm.

The email arrives as a ``.txt`` the operator's Gmail-to-Drive script drops into the NBA hub
(``CTG_GAME_SUMMARY/``; see ``docs/nba/ctg-game-summary.md``). This module never touches the
network or Gmail: it reads those files, stores them in a local SQLite cache outside git and
joins them to ESPN games by identity (teams, date, both scores).

What the data is, and is not:

* ``fav``/``fav_by`` is a closing-style spread of **unknown book and time**. Treat it like ESPN's
  ``pickcenter``: a coarse close. There is no total and no moneyline.
* The player sections are **selected on the outcome** ("better/worse than typical"). Absence from
  the list does not mean typical, and the lists must not be used as unbiased samples. They are
  stored for diagnostics only; nothing here feeds pricing.
* A missing "garbage time" line is read as *no garbage time*. That is an assumption, stored as
  ``garbage_sec = NULL`` (not 0) so a consumer can decide.
* Every row carries the email's own received time; reads are as-of safe on that stamp.
"""

from __future__ import annotations

import csv
import hashlib
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from outlier_nba.identity import name_key
from outlier_nba.ingest import ctg
from outlier_nba.ingest.ctg import resolve_ctg_team
from outlier_nba.ingest.espn import GameRow
from outlier_nba.ratings.possessions import ET

SUMMARY_DIR = "CTG_GAME_SUMMARY"
SUMMARY_GLOB = "*.txt"
SENDER_DOMAIN = "cleaningtheglass.com"
SCORE_TOL = 0  # both final scores must agree exactly with ESPN
DATE_TOL_DAYS = 1


class SummaryParseError(ValueError):
    """The file is not a usable CTG Game Summary email (the importer rejects it whole)."""


# --------------------------------------------------------------------------- records


@dataclass(frozen=True)
class SummaryPlayer:
    name: str
    key: str
    team: str
    direction: str  # "better" | "worse" than the player's typical box score
    minutes: int
    pts: int
    reb: int
    ast: int
    tov: int
    stl: int
    blk: int
    fouls: int
    fg2m: int
    fg2a: int
    fg3m: int
    fg3a: int
    ftm: int
    fta: int
    low_minutes: bool
    high_minutes: bool
    flags: str


@dataclass
class SummaryGame:
    away: str
    home: str
    away_pts: int
    home_pts: int
    ctg_game_id: str = ""
    section: str = ""  # "upset" | "favored_win"
    fav: str | None = None
    fav_by: float | None = None
    fav_won: bool | None = None
    fav_margin: int | None = None  # signed, favourite's perspective (+ won by, - lost by)
    point_diff: float | None = None  # CTG's own "(N point difference)", for cross-checking
    records: dict[str, tuple[int, int]] = field(default_factory=dict)
    garbage_sec: int | None = None
    players: list[SummaryPlayer] = field(default_factory=list)
    suspect: list[str] = field(default_factory=list)

    @property
    def ats_error(self) -> float | None:
        """Margin minus spread from the favourite's side: negative = favourite fell short."""
        if self.fav_margin is None or self.fav_by is None:
            return None
        return self.fav_margin - self.fav_by


@dataclass(frozen=True)
class SummaryEmail:
    message_id: str
    received_utc: datetime
    game_date: date  # the Eastern calendar day of the games recapped
    sha256: str
    games: tuple[SummaryGame, ...]
    unparsed_lines: tuple[str, ...]


# --------------------------------------------------------------------------- parsing

_TEAM = r"[A-Z]{2,4}"
_URL = re.compile(r"<?\(?https?://[^\s>)]+[>)]?")
_MD_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)]*)\)")
_GAME_ID = re.compile(r"game=(\d+)")
_SUBJECT = re.compile(r"Game Summary:\s*(\d{1,2})/(\d{1,2})/(\d{2,4})")
_SECTION = {"upsets": "upset", "wins by favored teams": "favored_win"}
_DIRECTION = re.compile(
    r"^(Better|Worse) box score stats than their typical performance$", re.IGNORECASE
)
# Overtime games carry a ``(OT)`` / ``(2OT)`` suffix. Without it the line is not a game start, so
# the game is dropped and its favourite line lands on the previous game.
_GAME_LINE = re.compile(rf"^({_TEAM}) (\d+) @ ({_TEAM}) (\d+)(?: \(\d?OT\))?$")
_FAV_LINE = re.compile(
    rf"^({_TEAM}) was favored by (\d+(?:\.\d+)?) (but lost|and won) by (\d+) "
    r"\((\d+(?:\.\d+)?) point difference\)$"
)
_RECORD_LINE = re.compile(rf"^({_TEAM}) is now (\d+)-(\d+), ({_TEAM}) is now (\d+)-(\d+)$")
_GARBAGE_LINE = re.compile(r"^Stats filter out (\d+):(\d{2}) of garbage time$")
_PLAYER_LINE = re.compile(rf"^- (.+?) \(({_TEAM})\): (.+)$")
_SHOOT = re.compile(r"(\d+)/(\d+) (2p|3p|ft)")
_COUNT = re.compile(r"\b(\d+) (pts|reb|ast|tov|stl|blk|fouls?)\b")
_MINUTES = re.compile(r"\bin (\d+) min\b")
_FLAGS = re.compile(r"\[([^\]]+)\]\s*$")
_BOILERPLATE = ("this automated cleaning the glass", "questions or ideas", "you're getting")


def _clean(line: str) -> tuple[str, str]:
    """``(text, ctg_game_id)`` with markdown links, bare URLs and ``*`` emphasis removed."""
    game_id = ""
    for _label, url in _MD_LINK.findall(line):
        hit = _GAME_ID.search(url)
        game_id = hit[1] if hit else game_id
    text = _MD_LINK.sub(r"\1", line)
    hit = _GAME_ID.search(text)
    game_id = hit[1] if hit and not game_id else game_id
    text = _URL.sub("", text).replace("<>", "").replace("()", "")
    return text.strip().strip("*").strip(), game_id


def _unfold(body: str) -> list[str]:
    """Body lines with Gmail's 78-column soft wraps re-joined.

    Only player bullets and the intro boilerplate wrap in practice; their continuation lines run
    until a blank line, the next bullet or a ``*`` heading. Game and favourite lines never wrap, so
    they are left alone.
    """
    out: list[str] = []
    wrapping = False
    for raw in body.splitlines():
        stripped = raw.strip()
        if not stripped:
            wrapping = False
            out.append(raw)
        elif wrapping and not stripped.startswith(("- ", "*")):
            out[-1] = f"{out[-1].rstrip()} {stripped}"
        else:
            wrapping = stripped.startswith("- ") or stripped.lower().startswith(_BOILERPLATE)
            out.append(raw)
    return out


def _split_header(text: str) -> tuple[dict[str, str], str]:
    head: dict[str, str] = {}
    lines = text.lstrip("﻿").splitlines()
    i = 0
    while i < len(lines) and lines[i].strip():
        key, sep, value = lines[i].partition(":")
        if not sep:
            raise SummaryParseError(f"header line without a colon: {lines[i]!r}")
        head[key.strip().lower()] = value.strip()
        i += 1
    return head, "\n".join(lines[i:])


def _received(head: dict[str, str]) -> datetime:
    raw = head.get("date", "")
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise SummaryParseError(f"missing or unreadable Date header: {raw!r}") from exc
    if stamp.tzinfo is None:
        raise SummaryParseError("Date header must carry a timezone (as-of safety)")
    return stamp.astimezone(UTC)


def _game_date(head: dict[str, str], received: datetime) -> date:
    hit = _SUBJECT.search(head.get("subject", ""))
    if not hit:
        raise SummaryParseError(f"not a Game Summary subject: {head.get('subject')!r}")
    month, day, year = int(hit[1]), int(hit[2]), int(hit[3])
    try:
        out = date(year + 2000 if year < 100 else year, month, day)
    except ValueError as exc:
        raise SummaryParseError(f"impossible subject date {hit[0]!r}") from exc
    lag = (received.astimezone(ET).date() - out).days
    if not 0 <= lag <= 3:  # the email follows the games it recaps by a day, never precedes them
        raise SummaryParseError(f"received {received.isoformat()} is {lag} days from {out}")
    return out


def _player(
    name: str, team: str, rest: str, direction: str, game: SummaryGame
) -> SummaryPlayer | None:
    if team not in (game.away, game.home):
        return None
    minutes = _MINUTES.search(rest)
    flag = _FLAGS.search(rest)
    shooting: Counter[str] = Counter()
    paren = re.search(r"\(([^)]*)\)", rest)
    if paren:
        for made, att, kind in _SHOOT.findall(paren[1]):
            shooting[f"{kind}m"] += int(made)
            shooting[f"{kind}a"] += int(att)
    counts: dict[str, int] = {}
    for value, label in _COUNT.findall(re.sub(r"\([^)]*\)", "", rest)):
        counts[label.rstrip("s") if label == "fouls" else label] = int(value)
    if "pts" not in counts or minutes is None:
        return None
    text = flag[1].lower() if flag else ""
    return SummaryPlayer(
        name=name, key=name_key(name), team=team, direction=direction, minutes=int(minutes[1]),
        pts=counts["pts"], reb=counts.get("reb", 0), ast=counts.get("ast", 0),
        tov=counts.get("tov", 0), stl=counts.get("stl", 0), blk=counts.get("blk", 0),
        fouls=counts.get("foul", 0),
        fg2m=shooting["2pm"], fg2a=shooting["2pa"], fg3m=shooting["3pm"], fg3a=shooting["3pa"],
        ftm=shooting["ftm"], fta=shooting["fta"],
        low_minutes="lower" in text, high_minutes="higher" in text, flags=flag[1] if flag else "",
    )  # fmt: skip


def _validate(game: SummaryGame) -> None:
    if game.fav is None:
        game.suspect.append("no_favorite_line")
        return
    pts = {game.away: game.away_pts, game.home: game.home_pts}
    other = game.home if game.fav == game.away else game.away
    if game.fav_margin is not None and pts[game.fav] - pts[other] != game.fav_margin:
        game.suspect.append("score_margin_mismatch")
    err = game.ats_error
    if err is not None and game.point_diff is not None and abs(abs(err) - game.point_diff) > 0.01:
        game.suspect.append("point_diff_mismatch")


def parse_summary(text: str) -> SummaryEmail:
    """Parse one saved email (header block, blank line, body). Rejects anything not CTG's."""
    head, body = _split_header(text)
    if SENDER_DOMAIN not in head.get("from", "").lower():
        raise SummaryParseError(f"not from {SENDER_DOMAIN}: {head.get('from')!r}")
    received = _received(head)
    game_day = _game_date(head, received)
    games: list[SummaryGame] = []
    unparsed: list[str] = []
    section, direction = "", ""
    current: SummaryGame | None = None
    for raw in _unfold(body):
        line, game_id = _clean(raw)
        low = line.lower()
        if not line:  # blank, or a bare link line: keep a game id it carries
            if current is not None and game_id:
                current.ctg_game_id = current.ctg_game_id or game_id
            continue
        if low.startswith(_BOILERPLATE):
            continue
        if low in _SECTION:
            section, direction, current = _SECTION[low], "", None
        elif (m := _DIRECTION.match(line)) and current is not None:
            direction = m[1].lower()
        elif (
            (m := _GAME_LINE.match(line))
            and (away := resolve_ctg_team(m[1]))
            and (home := resolve_ctg_team(m[3]))
        ):
            current = SummaryGame(away, home, int(m[2]), int(m[4]), game_id, section)
            games.append(current)
            direction = ""
        elif current is None:
            unparsed.append(line)
        elif _fav_line(current, line):
            pass
        elif m := _RECORD_LINE.match(line):
            for team, w, lo in ((m[1], m[2], m[3]), (m[4], m[5], m[6])):
                if resolved := resolve_ctg_team(team):
                    current.records[resolved] = (int(w), int(lo))
        elif m := _GARBAGE_LINE.match(line):
            current.garbage_sec = int(m[1]) * 60 + int(m[2])
        elif (m := _PLAYER_LINE.match(line)) and direction:
            team = resolve_ctg_team(m[2])
            player = _player(m[1], team, m[3], direction, current) if team else None
            if player is None:
                unparsed.append(line)
            else:
                current.players.append(player)
        else:
            unparsed.append(line)
    for game in games:
        _validate(game)
    if not games:
        raise SummaryParseError("no games found in the email body")
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return SummaryEmail(
        message_id=head.get("message-id", ""), received_utc=received, game_date=game_day,
        sha256=sha, games=tuple(games), unparsed_lines=tuple(unparsed),
    )  # fmt: skip


def _fav_line(game: SummaryGame, line: str) -> bool:
    m = _FAV_LINE.match(line)
    if not m:
        return False
    fav = resolve_ctg_team(m[1])
    if fav is None or fav not in (game.away, game.home):
        game.suspect.append("favorite_not_in_game")
        return True
    margin = int(m[4])
    game.fav, game.fav_by = fav, float(m[2])
    game.fav_won = m[3] == "and won"
    game.fav_margin = margin if game.fav_won else -margin
    game.point_diff = float(m[5])
    return True


# --------------------------------------------------------------------------- store

SCHEMA = """
CREATE TABLE IF NOT EXISTS cts_email (
    email_id     INTEGER PRIMARY KEY,
    file_sha256  TEXT NOT NULL UNIQUE,
    message_id   TEXT NOT NULL,
    game_date    TEXT NOT NULL,
    received_utc TEXT NOT NULL,
    source_path  TEXT,
    imported_utc TEXT NOT NULL,
    n_games      INTEGER NOT NULL,
    n_unparsed   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cts_game (
    email_id    INTEGER NOT NULL REFERENCES cts_email (email_id),
    game_date   TEXT NOT NULL,
    away        TEXT NOT NULL,
    home        TEXT NOT NULL,
    away_pts    INTEGER NOT NULL,
    home_pts    INTEGER NOT NULL,
    ctg_game_id TEXT NOT NULL,
    section     TEXT NOT NULL,
    fav         TEXT,
    fav_by      REAL,
    fav_margin  INTEGER,
    ats_error   REAL,
    away_w INTEGER, away_l INTEGER, home_w INTEGER, home_l INTEGER,
    garbage_sec INTEGER,
    suspect     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (email_id, away, home)
);
CREATE TABLE IF NOT EXISTS cts_player (
    email_id INTEGER NOT NULL,
    away TEXT NOT NULL, home TEXT NOT NULL,
    team TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL,
    direction TEXT NOT NULL, minutes INTEGER NOT NULL,
    pts INTEGER NOT NULL, reb INTEGER NOT NULL, ast INTEGER NOT NULL, tov INTEGER NOT NULL,
    stl INTEGER NOT NULL, blk INTEGER NOT NULL, fouls INTEGER NOT NULL,
    fg2m INTEGER NOT NULL, fg2a INTEGER NOT NULL, fg3m INTEGER NOT NULL, fg3a INTEGER NOT NULL,
    ftm INTEGER NOT NULL, fta INTEGER NOT NULL,
    low_minutes INTEGER NOT NULL, high_minutes INTEGER NOT NULL, flags TEXT NOT NULL,
    PRIMARY KEY (email_id, away, home, team, name_key),
    FOREIGN KEY (email_id, away, home) REFERENCES cts_game (email_id, away, home)
);
CREATE INDEX IF NOT EXISTS cts_game_date ON cts_game (game_date);
"""


def default_summary_store() -> Path:
    """Next to the CTG store, in the same local cache (never inside the repo or the hub)."""
    return ctg.default_store().parent / "ctg_summary.sqlite3"


def ensure_summary_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat(timespec="seconds")


def import_summary(
    conn: sqlite3.Connection,
    email: SummaryEmail,
    *,
    source_path: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Store one email. ``False`` when these exact bytes were already stored (idempotent)."""
    stamp = _iso(now or datetime.now(UTC))
    with conn:
        cur = conn.execute(
            "INSERT INTO cts_email (file_sha256, message_id, game_date, received_utc, source_path,"
            " imported_utc, n_games, n_unparsed) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (file_sha256) DO NOTHING",
            (email.sha256, email.message_id, email.game_date.isoformat(),
             _iso(email.received_utc), source_path, stamp, len(email.games),
             len(email.unparsed_lines)),
        )  # fmt: skip
        if cur.rowcount == 0:
            return False
        eid = int(cur.lastrowid or 0)
        for g in email.games:
            conn.execute(
                "INSERT INTO cts_game VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, email.game_date.isoformat(), g.away, g.home, g.away_pts, g.home_pts,
                 g.ctg_game_id, g.section, g.fav, g.fav_by, g.fav_margin, g.ats_error,
                 *(g.records.get(t, (None, None))[i] for t in (g.away, g.home) for i in (0, 1)),
                 g.garbage_sec, ",".join(g.suspect)),
            )  # fmt: skip
            for p in g.players:
                conn.execute(
                    "INSERT OR IGNORE INTO cts_player VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
                    "?,?,?,?,?,?,?)",
                    (eid, g.away, g.home, p.team, p.name, p.key, p.direction, p.minutes, p.pts,
                     p.reb, p.ast, p.tov, p.stl, p.blk, p.fouls, p.fg2m, p.fg2a, p.fg3m, p.fg3a,
                     p.ftm, p.fta, int(p.low_minutes), int(p.high_minutes), p.flags),
                )  # fmt: skip
    return True


@dataclass(frozen=True)
class StoredGame:
    game_date: date
    away: str
    home: str
    away_pts: int
    home_pts: int
    fav: str | None
    fav_by: float | None
    fav_margin: int | None
    ats_error: float | None
    garbage_sec: int | None
    suspect: str
    received_utc: datetime


def games_asof(conn: sqlite3.Connection, as_of_utc: datetime) -> list[StoredGame]:
    """Latest-received version of each game from emails received at or before ``as_of_utc``."""
    if as_of_utc.tzinfo is None:
        raise ValueError("as_of_utc must be timezone-aware")
    rows = conn.execute(
        "SELECT g.game_date, g.away, g.home, g.away_pts, g.home_pts, g.fav, g.fav_by,"
        " g.fav_margin, g.ats_error, g.garbage_sec, g.suspect, e.received_utc"
        " FROM cts_game AS g JOIN cts_email AS e USING (email_id)"
        " WHERE e.received_utc <= ? ORDER BY g.game_date, g.away, g.home, e.received_utc",
        (_iso(as_of_utc),),
    ).fetchall()
    latest: dict[tuple[str, str, str], StoredGame] = {}
    for r in rows:  # rows are ordered by received_utc, so the last write per key is the latest
        latest[(r[0], r[1], r[2])] = StoredGame(
            date.fromisoformat(r[0]), r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10],
            datetime.fromisoformat(r[11]),
        )  # fmt: skip
    return list(latest.values())


# --------------------------------------------------------------------------- hub sync


@dataclass
class SyncReport:
    counts: Counter[str] = field(default_factory=Counter)
    rejected: list[dict[str, str]] = field(default_factory=list)
    unparsed: list[dict[str, Any]] = field(default_factory=list)
    suspect: list[dict[str, str]] = field(default_factory=list)
    newest_received_utc: datetime | None = None


def find_summary_files(root: Path) -> list[Path]:
    return sorted((Path(root) / SUMMARY_DIR).glob(SUMMARY_GLOB))


def sync_from_hub(
    conn: sqlite3.Connection, root: Path, *, now: datetime | None = None
) -> SyncReport:
    """Import every saved email under ``<root>/CTG_GAME_SUMMARY`` (the hub is only read)."""
    ensure_summary_schema(conn)
    report = SyncReport()
    for path in find_summary_files(root):
        try:
            text = path.read_text(encoding="utf-8")
            email = parse_summary(text)
        except (OSError, UnicodeDecodeError, SummaryParseError) as exc:
            report.counts["rejected"] += 1
            report.rejected.append({"file": path.name, "reason": str(exc)})
            continue
        try:
            inserted = import_summary(conn, email, source_path=path.name, now=now)
        except sqlite3.IntegrityError as exc:
            # The email parsed but breaks a store identity constraint -- two games with the same
            # team pair in one file hit the cts_game primary key. ``import_summary`` runs inside
            # ``with conn``, so the whole email was rolled back and the store is unchanged. Report
            # it with the other rejections instead of aborting the sync and losing every later
            # file. Operational errors (locked store, full disk) still propagate.
            report.counts["rejected"] += 1
            report.rejected.append({"file": path.name, "reason": f"store rejected it: {exc}"})
            continue
        report.counts["imported" if inserted else "already_imported"] += 1
        if email.unparsed_lines:
            report.unparsed.append({"file": path.name, "lines": list(email.unparsed_lines)})
        for g in email.games:
            if g.suspect:
                report.suspect.append(
                    {"file": path.name, "game": f"{g.away}@{g.home}", "flags": ",".join(g.suspect)}
                )
        if report.newest_received_utc is None or email.received_utc > report.newest_received_utc:
            report.newest_received_utc = email.received_utc
    return report


# --------------------------------------------------------------------------- ESPN join


@dataclass(frozen=True)
class MatchedGame:
    game_id: str  # ESPN
    season: str
    day: date  # Eastern date of the ESPN tip-off
    home: str  # orientation from ESPN
    away: str
    neutral: bool
    spread_home: float | None  # home handicap at CTG's quoted close (-4.5: home favoured by 4.5)
    ats_error: float | None
    garbage_sec: int | None
    suspect: str


@dataclass(frozen=True)
class MatchResult:
    matched: tuple[MatchedGame, ...]
    counts: dict[str, int]
    espn_not_in_email: int  # ESPN games on emailed days with no email row (coverage, not an error)


def _eastern(game: GameRow) -> date:
    return game.start_utc.astimezone(ET).date()


def match_to_espn(summary: Iterable[StoredGame], espn: Sequence[GameRow]) -> MatchResult:
    """Join by team pair, Eastern date (+/- 1) and *both* final scores. Orientation is ESPN's."""
    by_pair: dict[frozenset[str], list[GameRow]] = {}
    for g in espn:
        by_pair.setdefault(frozenset((g.home, g.away)), []).append(g)
    counts: Counter[str] = Counter()
    matched: list[MatchedGame] = []
    used: set[str] = set()
    days: set[date] = set()
    for s in summary:
        days.add(s.game_date)
        near = [
            g for g in by_pair.get(frozenset((s.home, s.away)), [])
            if abs((_eastern(g) - s.game_date).days) <= DATE_TOL_DAYS
        ]  # fmt: skip
        if not near:
            counts["no_espn_game"] += 1
            continue
        want = {s.away: s.away_pts, s.home: s.home_pts}
        agree = [
            g for g in near
            if abs(g.home_pts - want[g.home]) <= SCORE_TOL and abs(g.away_pts - want[g.away]) <= SCORE_TOL
        ]  # fmt: skip
        if not agree:
            counts["score_disagrees"] += 1
            continue
        exact = [g for g in agree if _eastern(g) == s.game_date]
        pick = exact or agree
        if len(pick) != 1:
            counts["ambiguous"] += 1
            continue
        g = pick[0]
        if g.game_id in used:
            counts["duplicate_espn_game"] += 1
            continue
        used.add(g.game_id)
        spread = None
        if s.fav is not None and s.fav_by is not None:
            spread = -s.fav_by if s.fav == g.home else s.fav_by
        matched.append(
            MatchedGame(g.game_id, g.season, _eastern(g), g.home, g.away, g.neutral, spread,
                        s.ats_error, s.garbage_sec, s.suspect)
        )  # fmt: skip
        counts["matched"] += 1
    missing = sum(1 for g in espn if _eastern(g) in days and g.game_id not in used)
    return MatchResult(tuple(matched), dict(counts), missing)


# --------------------------------------------------------------------------- spread export

CLOSING_COLUMNS = (
    "game_id", "season", "date", "home", "away", "ml_home", "ml_away", "spread_home",
    "total_close", "total_open", "spread_open_home", "neutral",
)  # fmt: skip


def write_spread_csv(path: Path, matched: Iterable[MatchedGame]) -> int:
    """Spreads in the ``market/closing.py`` column layout (moneylines and totals left blank).

    ``closing.lines_from_csv`` requires both moneylines and drops these rows, on purpose: CTG
    gives no moneyline and we do not invent one. Read them back with :func:`spread_lines_from_csv`.
    Rows flagged ``suspect`` are not exported.
    """
    rows = [m for m in matched if m.spread_home is not None and not m.suspect]
    with Path(path).open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(CLOSING_COLUMNS)
        for m in sorted(rows, key=lambda x: (x.day, x.game_id)):
            writer.writerow([m.game_id, m.season, m.day.isoformat(), m.home, m.away, "", "",
                             f"{m.spread_home:g}", "", "", "", int(m.neutral)])  # fmt: skip
    return len(rows)


def spread_lines_from_csv(path: Path) -> dict[str, float]:
    """``game_id -> home handicap`` from :func:`write_spread_csv` output; bad cells are dropped."""
    out: dict[str, float] = {}
    with Path(path).open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            try:
                out[str(row["game_id"]).strip()] = float(row["spread_home"])
            except (KeyError, ValueError):
                continue
    return out


def newest_age(report: SyncReport, now: datetime | None = None) -> timedelta | None:
    """How stale the newest email is (a lapsed subscription or broken script shows up here)."""
    if report.newest_received_utc is None:
        return None
    return (now or datetime.now(UTC)) - report.newest_received_utc
