"""Prior-week tape matchup analysis for outlier_nfl.

Runs before (and feeds) player-prop calibration. For every slate game the
module compares each team's recent rush/pass/coverage tape to the opponent,
emits mismatch signals (RB rush, QB pass, slot/TE receiving, spread, total),
and applies those signals onto consensus player props.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime
import hashlib
import json
import logging
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from outlier_nfl.config import PROP_TIMES_SACKED, is_team_total, normalize_team
from outlier_nfl.calibration import attach_empirical_model_p, primary_spread, primary_total
from outlier_nfl.models import NflGameLine, NflPlayerProp
from outlier_nfl.roster import NFL_2026_FULL_DEPTH_CHARTS, get_team_depth_chart
from outlier_nfl.run_context import RunContext, SourceRecord, try_parse_utc
from outlier_nfl.tape_nflverse import TAPE_MAX_AGE_DAYS, _name_key, tape_team_lists

logger = logging.getLogger("outlier_nfl.matchup")

LEAKY_RUN_DEFENSE_GRADE = 45.0
LEAKY_RUN_YARDS_ALLOWED = 150.0
STRONG_RUSH_GRADE = 75.0
STRONG_RUSH_YARDS = 140.0
RUSH_GRADE_GAP = 25.0
LEAKY_PASS_DEFENSE_GRADE = 45.0
LEAKY_PASS_YARDS_ALLOWED = 280.0
STRONG_PASS_RUSH_GRADE = 70.0
STRONG_PASS_RUSH_SACKS = 3.0
FAVORITE_SPREAD = 5.5
GRIND_TOTAL = 47.5
SHOOTOUT_TOTAL = 50.5
HIGH_RUSH_ADJ = 0.20
# Strong pass rush -> QB sacks taken OVER. nflverse 2023-2025: next-game sacks
# 1.08x the QB's own prior rate vs 1.00x otherwise (n=319); passing yards were
# unaffected (r ~ 0), so the old PASS_YDS UNDER target was retired.
PASS_RUSH_SACK_ADJ = 0.08
REC_ADJ = 0.15
# Projected-score boosts (not yet backtested): an offense facing a defense missing
# first-string starters (tape ``defensive_starters_out``), and a run game that
# overpowers the opposing front.
DIDF_SCORE_BOOST = 3.5
# One missing starter is routine (16 of 27 injury-listed teams in 2026 week 4);
# the boost needs at least this many starters out on the same defense.
DIDF_MIN_STARTERS = 2
TRENCH_SCORE_BOOST = 3.5
# Indoor and retractable-roof home venues. In a competitive dome game with a
# trench or defensive-injury edge, totals above DOME_GRIND_TOTAL (up to
# GRIND_TOTAL) lean OVER instead of UNDER.
DOME_TEAMS: frozenset[str] = frozenset(
    {"ARI", "ATL", "DAL", "DET", "HOU", "IND", "LAC", "LAR", "LV", "MIN", "NO"}
)
DOME_GRIND_TOTAL = 43.5
# A favorite laying this many points or fewer keeps the lean when it owns the run game.
TRENCH_PROTECT_SPREAD = 2.5
# Clock-bleed pace deduction when an underdog owns a rushing mismatch against a leaky front.
# Long, grinding drives compress total game possessions (down from 11-12 to 8-9), suppressing
# total points even in indoor/dome venues.
GROUND_DOMINANCE_CLOCK_BLEED = 3.0
# Heavy favorites laying this many points or more suffer severe possession compression when
# the underdog controls the ground game, dampening cover probability.
HEAVY_FAVORITE_SPREAD = 7.0

# 2nd-half scenario helper (R-TOT-01); not wired into the pregame model:
# When |1H margin| >= 10.0 pts, the leading offense bleeds play-clock (-1.0 drive per team
# in the 2nd half / -18% 2nd-half scoring haircut), preventing +4.2 pt FG over-projection.
SECOND_HALF_CLOCK_BLEED_MARGIN = 10.0
SECOND_HALF_CLOCK_BLEED_DRIVES = -1.0
SECOND_HALF_CLOCK_BLEED_HAIRCUT = 0.18

# Weather / Low-Total Under Exposure Rule (REMOVE #1):
# Express low-total/high-wind unders via 1st-Half Unders (or cap total game-under exposure
# at 1.0u split 75% 1H / 25% FG) to avoid 4th-quarter hurry-up + Overtime variance.
WEATHER_UNDER_EXPOSURE_CAP_UNITS = 1.0
FIRST_HALF_WEATHER_UNDER_SHARE = 0.75


def apply_second_half_clock_bleed(
    first_half_home: float,
    first_half_away: float,
    second_half_home: float,
    second_half_away: float,
) -> tuple[float, float, bool]:
    """Apply an optional scenario haircut when |1H margin| >= 10 points.

    This helper does not alter build_matchup_script or simulate halftime outcomes.

    Returns ``(adjusted_2h_home, adjusted_2h_away, triggered)``.
    """
    margin_1h = abs(float(first_half_home) - float(first_half_away))
    if margin_1h >= SECOND_HALF_CLOCK_BLEED_MARGIN:
        factor = 1.0 - SECOND_HALF_CLOCK_BLEED_HAIRCUT
        return (
            round(float(second_half_home) * factor, 2),
            round(float(second_half_away) * factor, 2),
            True,
        )
    return float(second_half_home), float(second_half_away), False


@dataclass(frozen=True)
class PropSignal:
    """One recommended player or team-prop lean derived from a mismatch."""

    event_id: str
    player_name: str | None
    team: str
    market: str
    side: str
    tag: str
    reason: str
    confidence: str
    volume_adjustment: float


@dataclass(frozen=True)
class MatchupScript:
    """Highest-probability script and prop card for one NFL game."""

    event_id: str
    matchup: str
    home_team: str
    away_team: str
    script_type: str
    spread_lean: str
    total_lean: str
    home_score: float
    away_score: float
    home_spread: float
    total: float
    mismatches: tuple[str, ...]
    prop_signals: tuple[PropSignal, ...]
    notes: tuple[str, ...] = ()
    # market = quoted line; default = synthetic 45.5 / 24 / 21 placeholder.
    # A missing spread uses the same default flag. It is not a pick'em.
    total_source: str = "market"
    home_tt_source: str = "market"
    away_tt_source: str = "market"
    spread_source: str = "market"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["prop_signals"] = [asdict(s) for s in self.prop_signals]
        payload["mismatches"] = list(self.mismatches)
        payload["notes"] = list(self.notes)
        return payload


# A tape is built with ``before`` = its slate date; one more than a week older
# describes an earlier week's injuries/roles and is refused as stale (F02).
# The limit, TAPE_MAX_AGE_DAYS, lives in tape_nflverse (depth snapshots use it too).

# Hand-built Week-1 tapes shipped with the package/tests: fixture replays only (F02).
PACKAGED_TAPE_PATHS = (
    Path(__file__).resolve().parent / "tape" / "prior_week_tape.json",
    Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "nfl" / "prior_week_tape.json",
)


def _tape_teams(raw: Any) -> dict[str, dict[str, Any]]:
    teams = raw.get("teams", raw) if isinstance(raw, dict) else {}
    if not isinstance(teams, dict):
        return {}
    loaded = {}
    for code, row in teams.items():
        if not isinstance(row, dict):
            continue
        canonical = normalize_team(str(code)) or str(code).strip().upper()
        loaded[canonical] = dict(row)
    return loaded


@dataclass
class TapeEnvelope:
    """The one validated tape read of a run: team rows plus the raw envelope.

    Inactives, defensive starters out and the injury report all come from here,
    so a refused tape disables every tape-derived input at once.
    """

    teams: dict[str, dict[str, Any]] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    source: SourceRecord = field(
        default_factory=lambda: SourceRecord("tape", "UNAVAILABLE", "no tape found")
    )

    @property
    def admitted(self) -> bool:
        return self.source.status == "AVAILABLE"

    def team_lists(self, key: str) -> dict[str, list[str]]:
        """``{team: [names]}`` block ``key`` of the admitted tape (empty otherwise)."""
        return tape_team_lists(self.payload, key) if self.admitted else {}

    def injury_report(self) -> dict[str, list[str]] | None:
        """Inactives, or None unless an admitted tape confirms the report was fetched."""
        if not self.admitted or self.payload.get("injury_report_loaded") is not True:
            return None
        if not isinstance(self.payload.get("inactive"), dict):
            return None
        return self.team_lists("inactive")


def _tape_written_at(raw: Mapping[str, Any], path: Path) -> datetime:
    """When the tape became knowable: its own as-of claim, else fetch time, else mtime."""
    for key in ("as_of_utc", "fetched_at_utc"):
        stamp = try_parse_utc(raw.get(key))
        if stamp is not None:
            return stamp
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)


def tape_inadmissible_reason(raw: Mapping[str, Any], path: Path, ctx: RunContext,
                             written_at: datetime | None = None) -> str | None:
    """Why a local tape cannot be used at ``ctx`` (None when it is admissible).

    ``written_at`` replaces the stamp/mtime lookup; only ``load_tape_envelope``
    passes it, and only for bytes whose sha256 a caller vouched for.
    """
    season = raw.get("season")
    if season is None:
        return "envelope has no season"
    if ctx.season is None or str(season) != str(ctx.season):
        return f"tape season {season} != slate season {ctx.season}"
    before = str(raw.get("before") or "")
    if not before:
        return "envelope has no 'before' date"
    try:
        before_day = date.fromisoformat(before[:10])
    except ValueError:
        return f"unparseable 'before' {before!r}"
    if before_day > date.fromisoformat(ctx.slate_date):
        return f"built from games before {before_day}, after slate {ctx.slate_date}"
    age = (date.fromisoformat(ctx.slate_date) - before_day).days
    if age > TAPE_MAX_AGE_DAYS:
        return (f"stale: built from games before {before_day}, {age} days before slate "
                f"{ctx.slate_date} (max {TAPE_MAX_AGE_DAYS}; run with --refresh-tape)")
    if ctx.historical:  # retrospective or replay: the tape must predate as_of
        written = written_at or _tape_written_at(raw, path)
        if written > ctx.as_of_utc:
            return f"tape written {written.isoformat()} after as_of {ctx.as_of_iso}"
    return None


def load_tape_envelope(nfl_dir: Path | str, ctx: RunContext,
                       known_at: Mapping[str, datetime] | None = None) -> TapeEnvelope:
    """Read and admit the run's tape (F02: point-in-time tape only).

    Local ``tape/prior_week.json`` then ``tape/latest.json`` must match the slate
    season, carry a ``before`` date on or before the slate and, for a
    retrospective or replay run, have been knowable at ``as_of``. The packaged Week-1 tapes
    are used only in fixture mode; elsewhere a missing or refused tape yields no
    teams (REFUSED/UNAVAILABLE) rather than silently stale data.
    """
    root = Path(nfl_dir)
    candidates = [
        (root / "tape" / "prior_week.json", False),
        (root / "tape" / "latest.json", False),
    ]
    if ctx.mode == "fixture":
        candidates += [(p, True) for p in PACKAGED_TAPE_PATHS]
    refusals: list[str] = []
    for path, packaged in candidates:
        if not path.exists():
            continue
        try:
            data = path.read_bytes()
            raw = json.loads(data.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            refusals.append(f"{path.name}: unreadable ({exc})")
            continue
        teams = _tape_teams(raw)
        if not teams:
            refusals.append(f"{path.name}: no teams")
            continue
        sha = hashlib.sha256(data).hexdigest()
        reason = None if packaged else tape_inadmissible_reason(
            raw, path, ctx, (known_at or {}).get(sha))
        if reason:
            refusals.append(f"{path.name}: {reason}")
            continue
        return TapeEnvelope(
            teams=teams,
            payload=raw if isinstance(raw, dict) else {},
            source=SourceRecord(
                "tape", "AVAILABLE", "packaged fixture tape" if packaged else None,
                rows_admitted=len(teams), sha256=sha,
            ),
        )
    if refusals:
        return TapeEnvelope(source=SourceRecord("tape", "REFUSED", "; ".join(refusals)))
    if any(p.exists() for p in PACKAGED_TAPE_PATHS):
        reason = "no local tape; packaged tape is fixture-only (run with --refresh-tape)"
        return TapeEnvelope(source=SourceRecord("tape", "REFUSED", reason))
    return TapeEnvelope()


def load_prior_week_tape(nfl_dir: Path | str) -> dict[str, dict[str, Any]]:
    """Unvalidated tape teams for tests and research (pipeline runs use load_tape_envelope)."""
    root = Path(nfl_dir)
    search_paths = [
        root / "tape" / "prior_week.json",
        root / "tape" / "latest.json",
        *PACKAGED_TAPE_PATHS,
    ]
    for path in search_paths:
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading matchup tape %s: %s", path, exc)
            continue
        loaded = _tape_teams(raw)
        if loaded:
            return loaded
    return {}


def _num(row: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = row.get(key)
        if value is None or value == "":
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _text(row: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (list, tuple)) and value:
            first = value[0]
            if isinstance(first, str) and first.strip():
                return first.strip()
    return None


def _depth(team: str) -> dict[str, Any]:
    try:
        return get_team_depth_chart(team)
    except ValueError:
        return dict(NFL_2026_FULL_DEPTH_CHARTS.get(team.upper(), {}))


def _role_player(
    tape: Mapping[str, Any], team: str, role: str, inactive: Iterable[str] = (),
    static_fallback: bool = False,
) -> str | None:
    """Tape role, else (fixture runs only) the static 2026 chart's first active player.

    Without ``static_fallback`` a role the tape does not name is unknown (F18):
    the fixed 2026 chart is not evidence for another date or season. When every
    candidate is inactive the depth-chart default comes back and the caller's
    eligibility check drops it.
    """
    out = {_name_key(n) for n in inactive}

    def active(name: str | None) -> bool:
        return bool(name) and _name_key(name) not in out

    named = _text(tape, role)
    if active(named):
        return named
    if not static_fallback:
        return None
    chart = _depth(team)
    if role == "qb":
        qb = chart.get("starting_qb")
        return qb if active(qb) else None
    if role == "rb1":
        rbs = chart.get("rbs") or []
        return next((r for r in rbs if active(r)), rbs[0] if rbs else None)
    if role == "te":
        te = chart.get("te")
        return te if active(te) else None
    wrs = list(chart.get("wrs") or [])
    active_wrs = [w for w in wrs if active(w)]
    if role == "wr_slot":
        if len(active_wrs) > 1:
            return active_wrs[1]
        if active_wrs:
            return active_wrs[0]
        return wrs[1] if len(wrs) > 1 else (wrs[0] if wrs else None)
    if role == "wr_deep":
        if active_wrs:
            return active_wrs[0]
        return wrs[0] if wrs else None
    return None


EXPLICIT_GRADES = ("rush_offense", "rush_defense", "pass_defense", "pass_rush")


def _unit_score(tape: Mapping[str, Any]) -> dict[str, float | None]:
    """Unit grades; tape-provided grades are flagged ``<grade>_explicit`` = 1.0.

    Explicit grades (PFF, pressures, EPA, ...) decide their trigger alone; the
    raw yards/sacks fallbacks only apply when a grade was derived from them.
    """
    explicit = {
        f"{g}_explicit": 1.0 if _num(tape, g) is not None else None for g in EXPLICIT_GRADES
    }
    rush_off = _num(tape, "rush_offense")
    rush_def = _num(tape, "rush_defense")
    pass_off = _num(tape, "pass_offense", "qb_grade")
    pass_def = _num(tape, "pass_defense")
    pass_rush = _num(tape, "pass_rush")
    rush_yards = _num(tape, "rush_yards")
    pass_yards = _num(tape, "pass_yards")
    opp_rush = _num(tape, "opp_rush_yards_allowed")
    opp_pass = _num(tape, "opp_pass_yards_allowed")
    sacks = _num(tape, "sacks")
    qb_grade = _num(tape, "qb_grade", "pass_offense")

    if rush_off is None and rush_yards is not None:
        rush_off = max(20.0, min(99.0, 50.0 + (rush_yards - 110.0) * 0.25))
    if rush_def is None and opp_rush is not None:
        rush_def = max(20.0, min(99.0, 90.0 - (opp_rush - 90.0) * 0.30))
    if pass_off is None and pass_yards is not None:
        pass_off = max(20.0, min(99.0, 50.0 + (pass_yards - 220.0) * 0.12))
    if pass_def is None and opp_pass is not None:
        pass_def = max(20.0, min(99.0, 90.0 - (opp_pass - 200.0) * 0.20))
    if pass_rush is None and sacks is not None:
        pass_rush = max(20.0, min(99.0, 45.0 + sacks * 10.0))

    return {
        "rush_offense": rush_off,
        "rush_defense": rush_def,
        "pass_offense": pass_off,
        "pass_defense": pass_def,
        "pass_rush": pass_rush,
        "rush_yards": rush_yards,
        "pass_yards": pass_yards,
        "opp_rush_yards_allowed": opp_rush,
        "opp_pass_yards_allowed": opp_pass,
        "sacks": sacks,
        "qb_grade": qb_grade,
        **explicit,
    }


def _market_context(game_lines: Iterable[NflGameLine], home: str, away: str) -> dict[str, Any]:
    lines = [g for g in game_lines if g.scope == "full_game" and g.line is not None]

    home_spreads = [
        g for g in lines
        if g.market == "SPREAD" and (g.team == home or g.position == "HOME")
    ]
    # Primary lines come from the shared two-way-quote selection (F20); the
    # most-books heuristic below is only the fallback when nothing is priced.
    primary_away = primary_spread(
        [g for g in lines if g.market == "SPREAD"], away, home
    )
    if primary_away is not None:
        home_spread = -float(primary_away)
        if home_spread == 0:
            home_spread = 0.0
        spread_source = "market"
    elif home_spreads:
        best_spread = max(
            home_spreads,
            key=lambda x: (len(x.books or ()), -abs(x.best_odds - (-110) if x.best_odds else 999)),
        )
        home_spread = float(best_spread.line or 0.0)
        spread_source = "market"
    else:
        home_spread = 0.0
        spread_source = "default"

    game_totals = [
        g for g in lines
        if g.market == "TOTAL" and g.market_type == "GAMELINE" and g.position == "OVER"
    ]
    primary_game_total = primary_total(
        [g for g in lines if g.market == "TOTAL" and g.market_type == "GAMELINE"]
    )
    if primary_game_total is not None:
        total = primary_game_total
        total_source = "market"
    elif game_totals:
        best_total = max(
            game_totals,
            key=lambda x: (len(x.books or ()), -abs(x.best_odds - (-110) if x.best_odds else 999)),
        )
        if best_total.line is not None:
            total = float(best_total.line)
            total_source = "market"
        else:
            total = 45.5
            total_source = "default"
    else:
        total = 45.5
        total_source = "default"

    # `proposition` carries the raw feed string (normalizer sets
    # `proposition=str(raw_prop)`), so compare it through the canonical
    # is_team_total() predicate rather than against a handful of literal
    # spellings -- "TEAM_TOTAL_POINTS" / "Team Total Points" are real team
    # totals that a literal set silently drops, falling back to the 24/21
    # placeholder scores.
    team_totals = [
        g for g in lines if g.market_type == "TEAM_PROP" and is_team_total(g.proposition)
    ]
    home_tts = [g for g in team_totals if g.team == home]
    away_tts = [g for g in team_totals if g.team == away]

    home_best = max(home_tts, key=lambda x: len(x.books or ())) if home_tts else None
    away_best = max(away_tts, key=lambda x: len(x.books or ())) if away_tts else None
    home_primary, away_primary = primary_total(home_tts), primary_total(away_tts)
    if home_primary is not None:
        home_tt = home_primary
        home_tt_source = "market"
    elif home_best is not None and home_best.line is not None:
        home_tt = float(home_best.line)
        home_tt_source = "market"
    else:
        home_tt = 24.0
        home_tt_source = "default"
    if away_primary is not None:
        away_tt = away_primary
        away_tt_source = "market"
    elif away_best is not None and away_best.line is not None:
        away_tt = float(away_best.line)
        away_tt_source = "market"
    else:
        away_tt = 21.0
        away_tt_source = "default"

    return {
        "home_spread": home_spread,
        "total": total,
        "home_tt": home_tt,
        "away_tt": away_tt,
        "total_source": total_source,
        "home_tt_source": home_tt_source,
        "away_tt_source": away_tt_source,
        "spread_source": spread_source,
    }


def _is_leaky_run_d(unit: Mapping[str, float | None]) -> bool:
    rush_def = unit.get("rush_defense")
    opp_rush = unit.get("opp_rush_yards_allowed")
    if rush_def is not None and rush_def <= LEAKY_RUN_DEFENSE_GRADE:
        return True
    if unit.get("rush_defense_explicit"):
        return False
    return opp_rush is not None and opp_rush >= LEAKY_RUN_YARDS_ALLOWED


def _is_strong_rush(unit: Mapping[str, float | None]) -> bool:
    rush_off = unit.get("rush_offense")
    rush_yards = unit.get("rush_yards")
    if rush_off is not None and rush_off >= STRONG_RUSH_GRADE:
        return True
    if unit.get("rush_offense_explicit"):
        return False
    return rush_yards is not None and rush_yards >= STRONG_RUSH_YARDS


def _rush_gap(attack: Mapping[str, float | None], defend: Mapping[str, float | None]) -> float:
    off = attack.get("rush_offense")
    deff = defend.get("rush_defense")
    if off is None or deff is None:
        return 0.0
    return off - deff


def _is_leaky_pass_d(unit: Mapping[str, float | None]) -> bool:
    pass_def = unit.get("pass_defense")
    opp_pass = unit.get("opp_pass_yards_allowed")
    if pass_def is not None and pass_def <= LEAKY_PASS_DEFENSE_GRADE:
        return True
    if unit.get("pass_defense_explicit"):
        return False
    return opp_pass is not None and opp_pass >= LEAKY_PASS_YARDS_ALLOWED


def _is_strong_pass_rush(unit: Mapping[str, float | None]) -> bool:
    grade = unit.get("pass_rush")
    sacks = unit.get("sacks")
    if grade is not None and grade >= STRONG_PASS_RUSH_GRADE:
        return True
    if unit.get("pass_rush_explicit"):
        return False
    return sacks is not None and sacks >= STRONG_PASS_RUSH_SACKS


def _signal(
    event_id: str,
    player: str | None,
    team: str,
    market: str,
    side: str,
    tag: str,
    reason: str,
    confidence: str,
    adj: float,
) -> PropSignal:
    return PropSignal(
        event_id=event_id,
        player_name=player,
        team=team,
        market=market,
        side=side,
        tag=tag,
        reason=reason,
        confidence=confidence,
        volume_adjustment=adj,
    )


def build_matchup_script(
    event_id: str,
    home_team: str,
    away_team: str,
    game_lines: list[NflGameLine],
    tapes: Mapping[str, Mapping[str, Any]] | None = None,
    injuries: Iterable[str] | None = None,
    defensive_out: Mapping[str, Sequence[str]] | None = None,
    static_fallback: bool = False,
) -> MatchupScript:
    """Build the highest-probability script and mismatch card for one game.

    ``injuries`` is the flat inactive list used to drop players from signals;
    ``defensive_out`` maps team -> first-string defenders ruled out and drives
    the defensive-injury score boost.
    """
    home = home_team.strip().upper()
    away = away_team.strip().upper()
    tape_map = {str(k).upper(): dict(v) for k, v in (tapes or {}).items()}
    home_tape = tape_map.get(home, {})
    away_tape = tape_map.get(away, {})
    home_unit = _unit_score(home_tape)
    away_unit = _unit_score(away_tape)
    ctx = _market_context(game_lines, home, away)
    inactive = {_name_key(name) for name in (injuries or []) if name}

    signals: list[PropSignal] = []
    mismatches: list[str] = []
    notes: list[str] = []
    score_boost: dict[str, float] = {home: 0.0, away: 0.0}

    # Points only: degrading the defense's unit grades as well would re-trigger the
    # trench mismatch below and count the same injuries twice.
    out_by_team = {
        str(t).strip().upper(): [n for n in names if n] for t, names in (defensive_out or {}).items()
    }
    for defend_team, attack_team in ((home, away), (away, home)):
        out = out_by_team.get(defend_team) or []
        if len(out) < DIDF_MIN_STARTERS:
            continue
        score_boost[attack_team] += DIDF_SCORE_BOOST
        names = ", ".join(out[:3])
        mismatches.append(f"{attack_team} offense vs depleted {defend_team} defense ({names})")
        notes.append(
            f"DIDF: {defend_team} missing defensive starters ({names}); "
            f"+{DIDF_SCORE_BOOST:.1f} pts to {attack_team}."
        )

    def _eligible(name: str | None) -> str | None:
        if not name:
            return None
        if _name_key(name) in inactive:
            return None
        return name

    def rush_mismatch(attack_team: str, defend_team: str) -> None:
        attack_tape = home_tape if attack_team == home else away_tape
        attack_unit = home_unit if attack_team == home else away_unit
        defend_unit = home_unit if defend_team == home else away_unit
        gap = _rush_gap(attack_unit, defend_unit)
        if not (
            (_is_strong_rush(attack_unit) and _is_leaky_run_d(defend_unit)) or gap >= RUSH_GRADE_GAP
        ):
            return
        score_boost[attack_team] += TRENCH_SCORE_BOOST
        notes.append(
            f"Trench mismatch: {attack_team} run game overpowers {defend_team} front; "
            f"+{TRENCH_SCORE_BOOST:.1f} pts to {attack_team}."
        )
        rb1 = _eligible(_role_player(attack_tape, attack_team, "rb1", inactive, static_fallback))
        if not rb1:
            return
        mismatches.append(f"{rb1} rush vs {defend_team} run D")
        signals.append(
            _signal(
                event_id,
                rb1,
                attack_team,
                "RUSH_YDS",
                "OVER",
                "MATCHUP_RUSH_MISMATCH",
                f"{attack_team} rush tape overpowers {defend_team} run defense",
                "HIGH",
                HIGH_RUSH_ADJ,
            )
        )
        signals.append(
            _signal(
                event_id,
                rb1,
                attack_team,
                "ANYTIME_TD",
                "OVER",
                "MATCHUP_RUSH_MISMATCH",
                f"{rb1} goal-line and explosive rush role vs leaky run D",
                "HIGH",
                0.10,
            )
        )

    def pass_suppress(pass_rush_team: str, qb_team: str) -> None:
        rush_unit = home_unit if pass_rush_team == home else away_unit
        qb_tape = home_tape if qb_team == home else away_tape
        # The pass rush drives sacks; a weak-QB gate added nothing in the backtest.
        if not _is_strong_pass_rush(rush_unit):
            return
        qb = _eligible(_role_player(qb_tape, qb_team, "qb", inactive, static_fallback))
        if not qb:
            return
        grade = rush_unit.get("pass_rush")
        mismatches.append(f"{pass_rush_team} pass rush vs {qb}")
        signals.append(
            _signal(
                event_id,
                qb,
                qb_team,
                PROP_TIMES_SACKED,
                "OVER",
                "MATCHUP_PASS_SUPPRESS",
                f"{qb} sacks vs {pass_rush_team} pass rush (grade {grade:.0f})"
                if grade is not None else f"{qb} sacks vs {pass_rush_team} pass rush",
                "MEDIUM",
                PASS_RUSH_SACK_ADJ,
            )
        )

    def coverage_leak(pass_team: str, defend_team: str, favorite: bool) -> None:
        defend_unit = home_unit if defend_team == home else away_unit
        if not _is_leaky_pass_d(defend_unit):
            return
        pass_tape = home_tape if pass_team == home else away_tape
        te = _eligible(_role_player(pass_tape, pass_team, "te", inactive, static_fallback))
        slot = _eligible(_role_player(pass_tape, pass_team, "wr_slot", inactive, static_fallback))
        mismatches.append(f"{pass_team} underneath vs {defend_team} secondary")
        if te:
            signals.append(
                _signal(
                    event_id,
                    te,
                    pass_team,
                    "REC_YDS",
                    "OVER",
                    "MATCHUP_COVERAGE_LEAK",
                    f"{te} seams/YAC vs leaky {defend_team} secondary",
                    "HIGH" if favorite else "MEDIUM",
                    REC_ADJ,
                )
            )
        if slot:
            signals.append(
                _signal(
                    event_id,
                    slot,
                    pass_team,
                    "REC_YDS",
                    "OVER",
                    "MATCHUP_COVERAGE_LEAK",
                    f"{slot} slot volume vs leaky {defend_team} secondary",
                    "MEDIUM",
                    REC_ADJ,
                )
            )

    rush_mismatch(home, away)
    rush_mismatch(away, home)
    pass_suppress(home, away)
    pass_suppress(away, home)
    home_spread = ctx["home_spread"]
    if home_spread < 0:
        favorite_is_home: bool | None = True
        favorite: str | None = home
    elif home_spread > 0:
        favorite_is_home = False
        favorite = away
    else:
        favorite_is_home = None
        favorite = None

    coverage_leak(home, away, favorite=(favorite_is_home is True))
    coverage_leak(away, home, favorite=(favorite_is_home is False))

    abs_spread = abs(home_spread)
    total = ctx["total"]
    has_fav_rush = (
        any(
            s.tag == "MATCHUP_RUSH_MISMATCH" and s.team == favorite and s.market == "RUSH_YDS"
            for s in signals
        )
        if favorite
        else False
    )
    has_dog_rush = (
        any(
            s.tag == "MATCHUP_RUSH_MISMATCH" and s.team != favorite and s.market == "RUSH_YDS"
            for s in signals
        )
        if favorite
        else False
    )
    underdog = (away if favorite_is_home else home) if favorite else None

    if favorite and abs_spread >= FAVORITE_SPREAD and total <= GRIND_TOTAL and (has_fav_rush or not tape_map):
        script_type = "FRONT_RUNNER_GRIND"
        spread_lean = "HOME" if favorite_is_home else "AWAY"
        total_lean = "UNDER"
        notes.append("Favorite grind: run the ball, cap opponent pass yards, under total.")
    elif total >= SHOOTOUT_TOTAL:
        script_type = "SHOOTOUT"
        spread_lean = (
            "HOME" if (favorite_is_home is True) else ("AWAY" if (favorite_is_home is False) else "NEUTRAL")
        )
        total_lean = "OVER"
        notes.append("High total: both pass games stay on schedule.")
    else:
        script_type = "COMPETITIVE"
        spread_lean = (
            "HOME" if (favorite_is_home is True) else ("AWAY" if (favorite_is_home is False) else "NEUTRAL")
        )
        dome_edge = (
            home in DOME_TEAMS
            and DOME_GRIND_TOTAL < total <= GRIND_TOTAL
            and any(score_boost.values())
            and not has_dog_rush
        )
        if dome_edge:
            total_lean = "OVER"
            notes.append(
                f"Dome pace ({home}): indoor venue plus a trench/injury edge; "
                f"OVER {total:.1f} instead of the outdoor grind UNDER."
            )
        elif has_dog_rush and underdog:
            total_lean = "UNDER"
            notes.append(
                f"Ground dominance clock bleed: underdog ({underdog}) rush mismatch burns clock "
                f"(-{GROUND_DOMINANCE_CLOCK_BLEED:.1f} pts total adjustment); lean UNDER {total:.1f}."
            )
        else:
            total_lean = "UNDER" if total <= GRIND_TOTAL else "OVER"

    # Underdog ground control on heavy spreads: possession compression suppresses blowout margins
    if favorite and abs_spread >= HEAVY_FAVORITE_SPREAD and has_dog_rush and underdog:
        spread_lean = "AWAY" if favorite_is_home else "HOME"
        notes.append(
            f"Underdog ground control ({underdog}): heavy favorite laying {abs_spread:.1f} "
            "suffers possession compression; lean dog to cover."
        )
    elif favorite and abs_spread <= TRENCH_PROTECT_SPREAD and has_fav_rush:
        spread_lean = "HOME" if favorite_is_home else "AWAY"
        notes.append(
            f"Trench protection: {favorite} owns the run game at {abs_spread:.1f}; "
            "lean stays on the favorite."
        )

    if script_type == "FRONT_RUNNER_GRIND" and favorite and underdog:
        fav_tt = ctx["home_tt"] if favorite_is_home else ctx["away_tt"]
        dog_tt = ctx["away_tt"] if favorite_is_home else ctx["home_tt"]
        fav_score = float(round(fav_tt + min(score_boost[favorite], 1.5)))
        dog_suppression = max(2.5, score_boost[favorite] + 2.0) - score_boost[underdog]
        dog_score = max(0.0, float(round(dog_tt - dog_suppression)))
        if fav_score + dog_score >= total:
            dog_score = max(0.0, float(math.floor(total - fav_score - 0.5)))
        if fav_score - dog_score <= abs_spread:
            fav_score = float(math.ceil(dog_score + abs_spread + 0.5))
        if favorite_is_home:
            home_score, away_score = fav_score, dog_score
        else:
            away_score, home_score = fav_score, dog_score
    elif has_dog_rush and favorite and underdog:
        fav_tt = ctx["home_tt"] if favorite_is_home else ctx["away_tt"]
        dog_tt = ctx["away_tt"] if favorite_is_home else ctx["home_tt"]
        fav_score = max(0.0, float(math.floor(fav_tt + score_boost[favorite] - GROUND_DOMINANCE_CLOCK_BLEED)))
        dog_score = max(0.0, float(math.floor(dog_tt + score_boost[underdog] - 1.5)))
        if favorite_is_home:
            home_score, away_score = fav_score, dog_score
        else:
            away_score, home_score = fav_score, dog_score
    else:
        if total_lean == "UNDER" and not any(score_boost.values()):
            home_score = max(0.0, float(math.floor(ctx["home_tt"])))
            away_score = max(0.0, float(math.floor(ctx["away_tt"])))
        else:
            home_score = max(0.0, float(round(ctx["home_tt"] + score_boost[home])))
            away_score = max(0.0, float(round(ctx["away_tt"] + score_boost[away])))

    if home_score == away_score and abs_spread > 0 and favorite:
        eff_total = (
            float(math.floor(total - 0.5))
            if total_lean == "UNDER"
            else float(math.ceil(total + 0.5))
        )
        fav_pts = float(math.ceil((eff_total + abs_spread) / 2.0))
        dog_pts = max(0.0, eff_total - fav_pts)
        if fav_pts - dog_pts <= abs_spread:
            fav_pts += 1.0
            dog_pts = max(0.0, dog_pts - 1.0)
        if favorite_is_home:
            home_score, away_score = fav_pts, dog_pts
        else:
            away_score, home_score = fav_pts, dog_pts

    if script_type == "FRONT_RUNNER_GRIND":
        if favorite_is_home is True and home_score <= away_score:
            home_score = away_score + 7.0
        elif favorite_is_home is False and away_score <= home_score:
            away_score = home_score + 7.0

    # MODEL_DIRECTION_CONSISTENCY_GATE: never allow projected score to contradict total_lean or spread_lean
    if tape_map:
        proj_total = home_score + away_score
        if total_lean == "UNDER" and proj_total > total:
            total_lean = "OVER"
            notes.append(
                f"Model direction consistency: projected total {proj_total:.1f} exceeds "
                f"market {total:.1f} due to trench/injury boost; lean OVER."
            )
        elif total_lean == "OVER" and proj_total < total:
            total_lean = "UNDER"
            notes.append(
                f"Model direction consistency: projected total {proj_total:.1f} is below "
                f"market {total:.1f}; lean UNDER."
            )
        if abs_spread > 0:
            cover_margin = (home_score - away_score) + home_spread
            if spread_lean == "HOME" and cover_margin < 0:
                spread_lean = "AWAY"
                notes.append(
                    f"Model direction consistency: projected margin ({home_score - away_score:+.1f}) "
                    f"fails to cover {home} {home_spread:+.1f}; lean AWAY."
                )
            elif spread_lean == "AWAY" and cover_margin > 0:
                spread_lean = "HOME"
                notes.append(
                    f"Model direction consistency: projected margin ({home_score - away_score:+.1f}) "
                    f"covers {home} {home_spread:+.1f}; lean HOME."
                )

    total_source = str(ctx.get("total_source") or "market")
    home_tt_source = str(ctx.get("home_tt_source") or "market")
    away_tt_source = str(ctx.get("away_tt_source") or "market")
    spread_source = str(ctx.get("spread_source") or "market")
    if spread_source == "default":
        spread_lean = ""
        notes.append("PLACEHOLDER spread (no quoted spread).")
    if total_source == "default":
        notes.append("PLACEHOLDER total 45.5 (no quoted game total).")
    if home_tt_source == "default" or away_tt_source == "default":
        notes.append(
            f"PLACEHOLDER team totals "
            f"(home={home_tt_source}, away={away_tt_source}; defaults 24/21)."
        )

    return MatchupScript(
        event_id=event_id,
        matchup=f"{away} @ {home}",
        home_team=home,
        away_team=away,
        script_type=script_type,
        spread_lean=spread_lean,
        total_lean=total_lean,
        home_score=float(home_score),
        away_score=float(away_score),
        home_spread=ctx["home_spread"],
        total=total,
        mismatches=tuple(mismatches),
        prop_signals=tuple(signals),
        notes=tuple(notes),
        total_source=total_source,
        home_tt_source=home_tt_source,
        away_tt_source=away_tt_source,
        spread_source=spread_source,
    )


def _event_team_codes(event: Mapping[str, Any]) -> tuple[str, str]:
    """Return (home, away) canonical team codes from a schedule event."""
    home_val = event.get("home")
    away_val = event.get("away")
    home_obj: dict[str, Any] = home_val if isinstance(home_val, dict) else {}
    away_obj: dict[str, Any] = away_val if isinstance(away_val, dict) else {}
    home_raw = home_obj.get("alias") or home_obj.get("name") or event.get("home_team") or "HOME"
    away_raw = away_obj.get("alias") or away_obj.get("name") or event.get("away_team") or "AWAY"
    home = normalize_team(str(home_raw)) or str(home_raw).strip().upper()
    away = normalize_team(str(away_raw)) or str(away_raw).strip().upper()
    return home, away


def build_matchup_scripts(
    game_lines: list[NflGameLine],
    tapes: Mapping[str, Mapping[str, Any]] | None = None,
    injuries_by_event: Mapping[str, Iterable[str]] | None = None,
    slate_events: Iterable[Mapping[str, Any]] | None = None,
    defensive_out_by_team: Mapping[str, Sequence[str]] | None = None,
    static_fallback: bool = False,
) -> list[MatchupScript]:
    """Build one script per unique event_id on the slate, including games with no lines yet.

    ``defensive_out_by_team`` is the tape's ``defensive_starters_out`` block.
    ``static_fallback`` (fixture runs only) fills roles the tape lacks from the
    fixed 2026 charts (F18).
    """
    by_event: dict[str, list[NflGameLine]] = {}
    meta: dict[str, tuple[str, str]] = {}
    order: list[str] = []

    for event in slate_events or []:
        event_id = str(event.get("eventId") or event.get("id") or "")
        if not event_id or event_id in meta:
            continue
        home, away = _event_team_codes(event)
        meta[event_id] = (home, away)
        by_event[event_id] = []
        order.append(event_id)

    for line in game_lines:
        if not line.event_id:
            continue
        if line.event_id not in meta:
            meta[line.event_id] = (line.home_team, line.away_team)
            order.append(line.event_id)
        by_event.setdefault(line.event_id, []).append(line)

    scripts: list[MatchupScript] = []
    for event_id in order:
        home, away = meta[event_id]
        injured = (injuries_by_event or {}).get(event_id, ())
        scripts.append(
            build_matchup_script(
                event_id=event_id,
                home_team=home,
                away_team=away,
                game_lines=by_event.get(event_id, []),
                tapes=tapes,
                injuries=injured,
                defensive_out=defensive_out_by_team,
                static_fallback=static_fallback,
            )
        )
    return scripts


def _names_match(
    signal_name: str | None,
    prop_name: str,
    signal_team: str | None = None,
    prop_team: str | None = None,
) -> bool:
    if not signal_name:
        return False
    if signal_team and prop_team and signal_team.strip().upper() != prop_team.strip().upper():
        return False
    left = signal_name.casefold().split()
    right = prop_name.casefold().split()
    if left == right:
        return True
    if len(left) >= 2 and right[: len(left)] == left:
        return True
    if len(right) >= 2 and left[: len(right)] == right:
        return True
    return False


REGRESSION_TAGS = frozenset({"EFFICIENCY_HOT", "EFFICIENCY_COLD"})


def _direction(signal: PropSignal) -> int:
    return 1 if signal.side == "OVER" else -1


def resolve_signal_conflicts(
    signals: list[PropSignal],
) -> tuple[list[PropSignal], list[str]]:
    """Regression signals win conflicts on the same prop.

    When an efficiency-regression signal and any other signal on one prop point
    in opposite directions, the opposing non-regression signals are dropped and
    reported as ``OVERRIDDEN_<tag>`` audit tags. Same-direction signals stack.
    """
    regression = [s for s in signals if s.tag in REGRESSION_TAGS]
    if not regression:
        return signals, []
    direction = _direction(regression[0])
    kept: list[PropSignal] = []
    overridden: list[str] = []
    for signal in signals:
        if signal.tag not in REGRESSION_TAGS and _direction(signal) != direction:
            overridden.append(f"OVERRIDDEN_{signal.tag}")
            continue
        kept.append(signal)
    return kept, overridden


def apply_matchup_signals(
    props: list[NflPlayerProp],
    scripts: list[MatchupScript],
) -> list[NflPlayerProp]:
    """Stack matchup mismatch tags and volume adjustments onto calibrated props.

    Ensures ``model_p`` is present from empirical hit rates when available
    (preserves an already-set model_p). Never copies implied_probability.
    """
    by_event = {script.event_id: script for script in scripts}
    updated: list[NflPlayerProp] = []
    for prop in props:
        script = by_event.get(prop.event_id)
        if script is None:
            updated.append(attach_empirical_model_p(prop))
            continue
        tags = list(prop.calibration_tags)
        protected = bool({"DEFICIT_VOLUME_RISK", "SHELL_COVERAGE_DEEP_HAIRCUT"} & set(tags))
        adj = prop.calibrated_volume_adjustment
        matched = False
        fade = False
        high_over = False
        candidates = [
            signal
            for signal in script.prop_signals
            if signal.market == prop.market
            and _names_match(signal.player_name, prop.player_name, signal.team, prop.team)
        ]
        candidates, overridden = resolve_signal_conflicts(candidates)
        for tag in overridden:
            if tag not in tags:
                tags.append(tag)
        for signal in candidates:
            own_side = signal.side == prop.position
            # An under signal still fades the over (weather). An over signal does not tag the under.
            fade_over = signal.side == "UNDER" and prop.position == "OVER"
            if not own_side and not fade_over:
                continue
            matched = True
            if signal.tag not in tags:
                tags.append(signal.tag)
            if fade_over:
                adj = (adj or 0.0) + signal.volume_adjustment
                fade = True
            elif signal.side == "OVER" and prop.position == "OVER":
                if protected:
                    continue
                adj = (adj or 0.0) + signal.volume_adjustment
                if signal.confidence == "HIGH":
                    high_over = True
            elif signal.side == "UNDER" and prop.position == "UNDER":
                # Play the under: tag only. Do not apply the fade haircut.
                continue
        if not matched:
            updated.append(attach_empirical_model_p(prop))
            continue
        if fade and "MATCHUP_FADE" not in tags:
            tags.append("MATCHUP_FADE")
        tier = prop.confidence_tier or "STANDARD"
        if high_over and not protected and tier in {"STANDARD", None, ""}:
            tier = "TIER_2_STRONG"
        if adj is not None:
            adj = round(adj, 2)
        updated.append(
            attach_empirical_model_p(
                replace(
                    prop,
                    calibration_tags=tuple(tags),
                    calibrated_volume_adjustment=adj,
                    confidence_tier=tier,
                )
            )
        )
    return updated


def scripts_to_records(scripts: list[MatchupScript]) -> list[dict[str, Any]]:
    records = []
    for script in scripts:
        spread, total = _checked_script_leans(script)
        records.append({
            **script.to_dict(),
            "published_spread_lean": spread,
            "published_total_lean": total,
        })
    return records


def score_consistency(
    home_score: int, away_score: int, home_line: float, total: float,
    spread_side: str, total_side: str,
) -> tuple[str, str]:
    """Check the displayed score against the quoted home spread and total."""
    cover = home_score - away_score + home_line
    points = home_score + away_score - total
    spread_ok = (spread_side == "HOME" and cover > 0) or (spread_side == "AWAY" and cover < 0)
    total_ok = (total_side == "OVER" and points > 0) or (total_side == "UNDER" and points < 0)
    return (
        spread_side if spread_ok or spread_side == "NEUTRAL" else "HOLD",
        total_side if total_ok else "HOLD",
    )


def _checked_script_leans(script: MatchupScript) -> tuple[str, str]:
    spread, total = score_consistency(
        round(script.home_score), round(script.away_score),
        script.home_spread, script.total, script.spread_lean, script.total_lean,
    )
    return spread, total if script.total_source != "default" else "HOLD"


def render_matchup_markdown(
    script: MatchupScript | None,
    env: Mapping[str, Any] | None = None,
    props: Sequence[Mapping[str, Any]] | None = None,
    date: str = "",
) -> str:
    """Render a per-game betting script from matchup analysis + market env."""
    env = env or {}
    home = (script.home_team if script else env.get("home_team")) or "HOME"
    away = (script.away_team if script else env.get("away_team")) or "AWAY"
    matchup = script.matchup if script else env.get("matchup") or f"{away} @ {home}"
    lines = [
        f"# {matchup} — MATCHUP GAME SCRIPT",
        f"**Date:** {date}",
        "",
        "## 1. Highest-probability outcome",
        "",
    ]
    if script:
        src_bits = []
        if script.spread_source == "default":
            src_bits.append("spread=default")
        if script.total_source == "default":
            src_bits.append("total=default")
        if script.home_tt_source == "default" or script.away_tt_source == "default":
            src_bits.append("team_totals=default")
        src_note = f" ⚠️ PLACEHOLDER ({', '.join(src_bits)})" if src_bits else ""
        lines.append(
            f"- **Script:** `{script.script_type}` | "
            f"**Projected:** {home} {script.home_score:.0f}, {away} {script.away_score:.0f}"
            f"{src_note}"
        )
        spread_side, total_side = _checked_script_leans(script)
        if script.spread_source == "default":
            # A missing quote is a placeholder, not a pick'em lean at +0.0.
            lines.append("- **Spread:** placeholder (no quoted spread)")
        elif spread_side == "HOLD":
            lines.append(
                f"- **Spread lean:** HOLD ({home} {script.home_spread:+.1f}; "
                "requires a verified cover and push distribution at this line)."
            )
        else:
            # Name the backed side with its own line: "AWAY (ATL -1.5)", not "AWAY (+1.5 NO)".
            backed = (f"{away} {-script.home_spread:+.1f}" if spread_side == "AWAY"
                      else f"{home} {script.home_spread:+.1f}")
            lines.append(f"- **Spread lean:** {spread_side} ({backed})")
        total_tag = " (placeholder)" if script.total_source == "default" else ""
        lines.append(f"- **Total lean:** {total_side} {script.total:.1f}{total_tag}")
        if script.mismatches:
            lines.append("- **Mismatches:**")
            for item in script.mismatches:
                lines.append(f"  - {item}")
    spread = env.get("primary_spread_line")
    total = env.get("primary_total_line")
    if spread is not None or total is not None:
        lines.extend(["", "## 2. Consensus market", ""])
        if script is not None and script.spread_source != "default":
            lines.append(f"- **Spread:** {home} {script.home_spread:+.1f}")
        elif script is None and spread is not None:
            lines.append(f"- **Spread:** {home} {float(spread):+.1f}")
        if script is not None and script.total_source != "default":
            lines.append(f"- **Total:** {script.total:.1f}")
        elif script is None and total is not None:
            lines.append(f"- **Total:** {total}")

    lines.extend(["", "## 3. Matchup prop signals", ""])
    if script and script.prop_signals:
        lines.append("| Player | Market | Side | Conf | Tag | Why |")
        lines.append("| :--- | :--- | :---: | :---: | :--- | :--- |")
        for signal in script.prop_signals:
            player = signal.player_name or signal.team
            lines.append(
                f"| {player} | {signal.market} | {signal.side} | {signal.confidence} | "
                f"`{signal.tag}` | {signal.reason} |"
            )
    else:
        lines.append("_No prior-week tape mismatches. Market script only._")

    tagged = [
        p
        for p in (props or [])
        if any(str(tag).startswith("MATCHUP_") for tag in (p.get("calibration_tags") or []))
    ]
    if tagged:
        lines.extend(["", "## 4. Calibrated props carrying matchup tags", ""])
        for prop in tagged:
            adj = prop.get("calibrated_volume_adjustment")
            adj_txt = f" adj={adj:+.2f}" if adj is not None else ""
            lines.append(
                f"- **{prop.get('player_name')}** {prop.get('position')} "
                f"{prop.get('market')} {prop.get('line')} "
                f"[{', '.join(prop.get('calibration_tags') or [])}]{adj_txt}"
            )

    if script:
        if script.away_score > script.home_score:
            fav = away
            dog = home
            fav_score = script.away_score
            dog_score = script.home_score
        else:
            fav = home
            dog = away
            fav_score = script.home_score
            dog_score = script.away_score
        # R-DATA-01: Ensure front-runner team in Scenario 1 always aligns with the projected winner
        if script.away_score > script.home_score:
            fav, dog, fav_score, dog_score = away, home, script.away_score, script.home_score
        elif script.home_score > script.away_score:
            fav, dog, fav_score, dog_score = home, away, script.home_score, script.away_score
        lines.extend(["", "## 5. Three canonical scripts", ""])
        lines.append(
            f"### Scenario 1: Front-runner grind ({'BASE' if script.script_type == 'FRONT_RUNNER_GRIND' else 'ALT'})"
        )
        lines.append(
            f"- {fav} controls with the run game. Projected {fav} {fav_score:.0f}, {dog} {dog_score:.0f}."
        )
        lines.append(
            f"- Watch {fav}'s lead-back carry volume if it establishes an early lead."
        )
        if script.total_lean == "UNDER":
            lines.append(
                f"- Total execution rule: express low-total/weather unders via 1H UNDER "
                f"(or cap total game-under exposure at {WEATHER_UNDER_EXPOSURE_CAP_UNITS:.1f}u "
                f"split {FIRST_HALF_WEATHER_UNDER_SHARE:.0%} 1H / {1.0 - FIRST_HALF_WEATHER_UNDER_SHARE:.0%} FG; "
                "never stack Full-Game Under + Team-Total Under on top of 1H Under)."
            )
        lines.append("")
        lines.append(
            f"### Scenario 2: Competitive ({'BASE' if script.script_type == 'COMPETITIVE' else 'ALT'})"
        )
        lines.append(
            f"- One-score game. {dog} stays on schedule and both teams retain their neutral play mix."
        )
        lines.append("")
        lines.append(
            f"### Scenario 3: Shootout / upset ({'BASE' if script.script_type == 'SHOOTOUT' else 'ALT'})"
        )
        lines.append(
            f"- Both QBs push the ball. Only path that reliably wants OVER {script.total:.1f}."
        )
    lines.append("")
    return "\n".join(lines)
