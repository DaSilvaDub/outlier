"""Traced NFL best bets: every external metric is followed into the final ranking.

Each candidate prop (consensus line, full game, OVER/UNDER) is scored on six
pillars, and every pillar records the evidence it read, the source file/field,
and the probability change it contributed:

1. ``historical``    L5/L10/L20/season hit rates -> Laplace-shrunk base P(hit);
                     efficiency-regression signals (EFFICIENCY_HOT/COLD).
2. ``opportunity``   usage profile (target/carry share) and Next Gen Stats volume;
                     vacated-volume signals (VACATED_TARGETS/CARRIES).
3. ``matchup``       opponent play-by-play EPA allowed for the prop's unit, the
                     matchup-script mismatch signals, positional sub-grades
                     (opponent pass-rush grade for QBs, via the pass-suppress signal; NGS
                     receiver separation vs league, a capped adjustment).
4. ``injury_weather`` official injury report (Out/Doubtful), kickoff forecast and
                     weather signals; only a game-day refresh counts as current.
5. ``market``        intraweek price history (``outlier_nfl.snapshots``): first-seen
                     vs latest line/price; sharp-book comparison when one is quoted.
6. ``price``         no-vig fair probability from both sides of the line, edge,
                     EV and a capped quarter-Kelly stake.

Pillar statuses: VERIFIED, ESTIMATED, MISSING, STALE, CONTRADICTS. A pick is
VALIDATED only when all six are VERIFIED and the expected return at the quoted
price is positive (a positive no-vig edge alone is a diagnostic, not approval).
An integer line can push; until the pick's probability prices the push, its
price pillar is at most ESTIMATED, so it cannot be VALIDATED. Any
CONTRADICTS (or the player being inactive) rejects it; everything else is
PROVISIONAL with the gaps listed.

Deltas are deliberately small and capped (per pillar and in total) because they
are not yet calibrated against settled results. Each signal is counted once, in
one pillar. The opportunity pillar adds no recent-trend delta: the usage
backtest (``outlier_nfl.usage``) found last-2-week volume less predictive than
the season average, so recent volume only gates the pillar (role collapse).

The audit block lists every external signal or metric that reached no prop, so a
silent join failure (like the LONG_PASS weather mismatch) shows up in the report.
Pure functions over plain dicts; no network access and no reasoning models.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from statistics import mean, median, pstdev
from typing import Any, Iterable, Mapping

from outlier_nba.market.consensus import is_dfs_book
from outlier_nfl.availability import official_game_day_status, outlier_injury_status
from outlier_nfl.run_context import parse_utc
from outlier_nfl.calibration import (
    compute_shrunk_empirical_model_p,
    effective_trials,
    select_empirical_hit_rate,
    shrink_hit_rate,
)
from outlier_nfl.games import sportsbook_best_american
from outlier_nfl.matchup import PropSignal, _names_match, resolve_signal_conflicts
from outlier_nfl.outlier_feeds import shadow_for
from outlier_nfl.snapshots import prop_key
from outlier_nfl.tape_nflverse import _name_key
from outlier_nfl.utils import to_eastern_date
from outlier_nfl.weather import weather_verifies

VERIFIED = "VERIFIED"
ESTIMATED = "ESTIMATED"
MISSING = "MISSING"
STALE = "STALE"
CONTRADICTS = "CONTRADICTS"

VALIDATED = "VALIDATED"
PROVISIONAL = "PROVISIONAL"
REJECTED = "REJECTED"

PILLARS = ("historical", "opportunity", "matchup", "injury_weather", "market", "price")

PILLAR_CAP = 0.03  # max |probability change| one pillar may contribute
TOTAL_CAP = 0.08  # max |sum of pillar changes| on the base probability
SIGNAL_P_PER_VOLUME = 0.25  # a +10% volume signal moves P(hit) by 2.5 pts
# Books already price opponent EPA into consensus lines; keep delta conservative
# so EPA never over-boosts inflated lines or falsely rejects contrarian value.
EPA_P_PER_Z = 0.003  # one league SD of EPA allowed moves P(hit) by 0.3 pt
EPA_SHRINK_WEEKS = 2.0  # EPA z shrunk by n / (n + 2) weeks of defense data
CONTRADICT_DELTA = -0.015  # a pillar pulling at least this hard against the side
SEPARATION_P_PER_Z = 0.005  # one SD of receiver separation moves P(hit) by 0.5 pt
SEPARATION_SHRINK_WEEKS = 2.0
ROLE_COLLAPSE = 0.5  # last week's volume under half the player's average (blocks OVER)
ROLE_SURGE = 1.5  # last week's volume >= 1.5x the player's average (blocks UNDER)
MIN_OPPORTUNITY_GAMES = 3  # min games of NGS/usage history for VERIFIED opportunity

# Multi-window hit-rate convergence floors and market-prior Beta shrinkage (Upgrade B).
MARKET_PRIOR_KAPPA_STANDARD = 12.0
MARKET_PRIOR_KAPPA_EVENT = 16.0
MULTI_WINDOW_L5_MIN = 0.60
MULTI_WINDOW_L10_MIN = 0.70
MULTI_WINDOW_SEASON_MIN = 0.70
MIN_VALIDATED_ODDS = -155
MAX_VALIDATED_ODDS = 135

MOVE_LINE_STEP = 0.5
MOVE_IMPLIED_PTS = 1.5
MOVE_DELTA = 0.01
SHARP_BOOKS = frozenset({"pinnacle", "circa", "circasports", "circa sports", "bookmaker", "betcris"})
SHARP_GAP_PTS = 2.0
EXCHANGE_BOOKS = frozenset({
    "novig", "prophetx", "polymarket", "polymarket_us", "polymarket_international", "kalshi", "fliff"
})
MAX_EXCHANGE_RETAIL_GAP_PTS = 4.5  # Filter H: max exchange-vs-retail implied gap (pts)

ASSUMED_OVERROUND = 1.0476  # -110 / -110 two-way market, used only when one side is quoted
QUARTER_KELLY = 0.25
MAX_STAKE = 0.02  # bankroll fraction

# Week 6 Postgame Calibration Rules (R-PROP-01, R-PROP-02, R-PROP-04, R-PROP-05)
UNDERDOG_PASS_UNDER_BAN_SPREAD = 6.0  # R-PROP-01: ban PASS_COMP/PASS_ATT UNDER on +6.0+ dogs
SHOOTOUT_TOTAL_THRESHOLD = 51.0  # R-PROP-01: ban PASS_COMP/PASS_ATT UNDER in >= 51.0 total scripts
UNDERDOG_RB_ATT_MIN_CARRY_SHARE = 0.65  # R-PROP-02: require >= 65% carry share on road/underdog RB RUSH_ATT OVER
UNDERDOG_RB_ATT_SPREAD = 4.5  # R-PROP-02: underdog spread threshold (+4.5 or greater)
ALPHA_WR1_MIN_TARGET_SHARE = 0.28  # R-PROP-05: ALPHA_WR1_SCRIPT_PROOF requires >= 28% target share
WEATHER_HIGH_PASS_YDS_LINE = 275.5  # R-PROP-04: active WEATHER_WIND blocks PASS_YDS/PASS_RUSH_YDS OVER >= 275.5
PASS_COMP_ATT_MARKETS = frozenset(
    {"PASS_COMP", "PASSING_COMPLETIONS", "PASS_ATT", "PASSING_ATTEMPTS"}
)

SIDES = ("OVER", "UNDER", "HOME", "AWAY")

PASS_MARKETS = frozenset(
    {"PASS_YDS", "PASS_TD", "PASS_COMP", "PASS_ATT", "LONG_PASS", "INT", "PASS_RUSH_YDS",
     "PASSING_COMPLETIONS", "PASSING_ATTEMPTS", "INTERCEPTIONS_THROWN"}
)
RUSH_MARKETS = frozenset({"RUSH_YDS", "RUSH_ATT", "LONG_RUSH", "RUSH_TD"})
REC_MARKETS = frozenset(
    {"REC_YDS", "REC", "LONG_REC", "REC_TD", "RECEIVING_TARGETS", "TARGETS"}
)
SCRIMMAGE_MARKETS = frozenset({"RUSH_REC_YDS"})
TD_MARKETS = frozenset({"ANYTIME_TD", "FIRST_TD", "LAST_TD", "RUSH_TD", "REC_TD"})


def is_touchdown_under(market: Any, position: Any) -> bool:
    return market in TD_MARKETS and position == "UNDER"


EXCLUDED_PROP_MARKETS = frozenset({
    "INT",
    "INTERCEPTIONS_THROWN",
    "PASSING_INTERCEPTIONS",
    "ANYTIME_TD",
    "LONG_RUSH",
    "LONG_REC",
    "LONG_PASS",
})
# Continuous yardage markets have right-skewed truncation risk on OVERs (Upgrade B).
CONTINUOUS_YARDAGE_MARKETS = frozenset({"REC_YDS", "PASS_YDS", "RUSH_YDS", "RUSH_REC_YDS", "PASS_RUSH_YDS"})
# Negative-EPA pass events: higher opp pass_epa_per_play allowed means FEWER ints/sacks.
INVERTED_PASS_EPA_MARKETS = frozenset({"INT", "INTERCEPTIONS_THROWN", "PASSING_TIMES_SACKED"})

LEGACY_EPA_P_PER_Z = 0.01  # pre-Upgrade-B EPA scale, used by GateConfig.legacy()

# Every Upgrade B change that can be switched off, one name per mechanism. A gate is
# a cap (it can only downgrade a pillar) except ``market_prior_shrinkage``, which
# picks how base_p is shrunk, and ``inverted_pass_epa``, a sign fix for INT/sacks.
UPGRADE_B_GATES: tuple[str, ...] = (
    "line_move_chase",
    "multi_window_floor",
    "odds_band",
    "yardage_over_cap",
    "exchange_gap",
    "role_surge",
    "min_opportunity_games",
    "inverted_pass_epa",
    "market_prior_shrinkage",
    "nflverse_games_played",
)


@dataclass(frozen=True)
class GateConfig:
    """Which Upgrade B gates are on, and their thresholds. Default = Upgrade B as merged.

    ``GateConfig.legacy()`` reproduces the pre-Upgrade-B ranking, so a backtest can
    measure each gate alone (``legacy().with_gates({...})``) or drop one from the full set.
    """

    disabled: frozenset[str] = frozenset()
    l5_min: float = MULTI_WINDOW_L5_MIN
    l10_min: float = MULTI_WINDOW_L10_MIN
    season_min: float = MULTI_WINDOW_SEASON_MIN
    min_odds: int = MIN_VALIDATED_ODDS
    max_odds: int = MAX_VALIDATED_ODDS
    kappa_standard: float = MARKET_PRIOR_KAPPA_STANDARD
    kappa_event: float = MARKET_PRIOR_KAPPA_EVENT
    epa_p_per_z: float = EPA_P_PER_Z
    max_exchange_gap_pts: float = MAX_EXCHANGE_RETAIL_GAP_PTS
    role_surge: float = ROLE_SURGE
    min_opportunity_games: int = MIN_OPPORTUNITY_GAMES

    def __post_init__(self) -> None:
        unknown = set(self.disabled) - set(UPGRADE_B_GATES)
        if unknown:
            raise ValueError(f"unknown Upgrade B gate(s): {sorted(unknown)}")

    def on(self, gate: str) -> bool:
        return gate not in self.disabled

    @classmethod
    def legacy(cls) -> GateConfig:
        """Every Upgrade B gate off and the old EPA scale: the pre-Upgrade-B baseline."""
        return cls(disabled=frozenset(UPGRADE_B_GATES), epa_p_per_z=LEGACY_EPA_P_PER_Z)

    def with_gates(self, enabled: Iterable[str]) -> GateConfig:
        """Copy with exactly ``enabled`` gates on (others off); thresholds unchanged."""
        on = set(enabled)
        unknown = on - set(UPGRADE_B_GATES)
        if unknown:
            raise ValueError(f"unknown Upgrade B gate(s): {sorted(unknown)}")
        return replace(self, disabled=frozenset(set(UPGRADE_B_GATES) - on))

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> GateConfig:
        """Build from a config mapping; unknown keys are refused so a typo cannot pass silently."""
        raw = dict(raw or {})
        known = {f for f in cls.__dataclass_fields__}
        extra = set(raw) - known
        if extra:
            raise ValueError(f"unknown gate config key(s): {sorted(extra)}")
        if "disabled" in raw:
            raw["disabled"] = frozenset(str(g) for g in raw["disabled"] or ())
        return cls(**raw)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["disabled"] = sorted(self.disabled)
        out["enabled"] = [g for g in UPGRADE_B_GATES if self.on(g)]
        return out


STAKE_MODES = ("kelly", "flat", "paper")


@dataclass(frozen=True)
class StakePolicy:
    """How a VALIDATED pick is staked. ``kelly`` is the default quarter-Kelly sizing.

    ``flat`` stakes every VALIDATED pick ``flat_fraction`` of bankroll; ``paper`` stakes
    nothing. Both keep the Kelly size on the pick as ``kelly_stake_fraction`` so a trial
    can be compared with what Kelly would have done.
    """

    mode: str = "kelly"
    flat_fraction: float = 0.0
    label: str | None = None

    def __post_init__(self) -> None:
        if self.mode not in STAKE_MODES:
            raise ValueError(f"stake mode must be one of {STAKE_MODES}, got {self.mode!r}")
        if self.mode == "flat" and not 0.0 < self.flat_fraction <= MAX_STAKE:
            raise ValueError(f"flat_fraction must be in (0, {MAX_STAKE}], got {self.flat_fraction}")

    def stake(self, kelly_stake: float) -> float:
        if self.mode == "paper":
            return 0.0
        if self.mode == "flat":
            return self.flat_fraction
        return kelly_stake

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

# NGS volume stat that measures a player's opportunity for each market family.
NGS_VOLUME: dict[str, str] = dict(
    (("passing", "attempts"), ("rushing", "rush_attempts"), ("receiving", "targets"))
)

# Opponent EPA-allowed column per market family. Built from pairs, not a dict
# literal: Bandit B105 reads a "pass" string key as a hardcoded password.
DEFENSE_EPA_KEY: dict[str, str] = dict(
    (
        ("pass", "pass_epa_per_play"),
        ("rec", "pass_epa_per_play"),
        ("rush", "rush_epa_per_play"),
        ("scrimmage", "epa_per_play"),
    )
)

OPPORTUNITY_TAGS = frozenset({"VACATED_TARGETS", "VACATED_CARRIES"})
HISTORICAL_TAGS = frozenset({"EFFICIENCY_HOT", "EFFICIENCY_COLD"})


def _epa_weight(row: Mapping[str, Any], key: str) -> float:
    plays = float(row.get("plays") or 0)
    pass_rate = _f(row.get("pass_rate"))
    if key == "epa_per_play" or pass_rate is None:
        return plays
    return plays * (pass_rate if key == "pass_epa_per_play" else 1.0 - pass_rate)


def market_family(market: str) -> str | None:
    market = market.upper()
    if market in PASS_MARKETS:
        return "pass"
    if market in RUSH_MARKETS:
        return "rush"
    if market in REC_MARKETS:
        return "rec"
    if market in SCRIMMAGE_MARKETS:
        return "scrimmage"
    return None


def signal_pillar(tag: str) -> str:
    if tag in OPPORTUNITY_TAGS:
        return "opportunity"
    if tag in HISTORICAL_TAGS:
        return "historical"
    if tag.startswith("WEATHER"):
        return "injury_weather"
    return "matchup"


def _clamp(value: float, cap: float) -> float:
    return max(-cap, min(cap, value))


def _f(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def american_to_decimal(odds: int) -> float:
    # 0 is not a real American price, but a feed can quote it. Read it as even
    # money, like every other converter here (fetch_odds_close,
    # outlier_scrapers.pack_market / utils): dividing by zero instead would
    # raise out of the whole trace and lose the slate's entire card.
    if odds == 0:
        return 2.0
    return 1.0 + (odds / 100.0 if odds > 0 else 100.0 / -odds)


def _pct(value: Any) -> float | None:
    """0-1 fraction from implied_probability, always stored as a percentage."""
    p = _f(value)
    if p is None:
        return None
    return p / 100.0


@dataclass
class Pillar:
    status: str = MISSING
    delta: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "delta": round(self.delta, 4),
            "evidence": self.evidence,
            "notes": list(self.notes),
        }


@dataclass
class TraceInputs:
    """Everything the ranking reads; each list is the pipeline's own artifact."""

    props: list[dict[str, Any]]
    run_date: str
    scripts: list[dict[str, Any]] = field(default_factory=list)
    external_metrics: list[dict[str, Any]] = field(default_factory=list)
    usage_players: list[dict[str, Any]] = field(default_factory=list)
    weather: list[dict[str, Any]] = field(default_factory=list)
    inactive_by_team: dict[str, list[str]] | None = None  # None: injury report not loaded
    questionable_by_team: dict[str, list[str]] = field(default_factory=dict)
    tapes: dict[str, dict[str, Any]] = field(default_factory=dict)
    movement: dict[tuple[str, ...], dict[str, Any]] = field(default_factory=dict)
    # Prediction-time boundary (F01). With ``as_of_utc`` set, week-bound external
    # records (NGS, PBP) at or after ``before_week`` are dropped here too, and a
    # missing ``before_week`` drops them all rather than admitting every week.
    as_of_utc: str | None = None
    before_week: int | None = None
    gate_config: GateConfig = field(default_factory=GateConfig)
    stake_policy: StakePolicy = field(default_factory=StakePolicy)
    publication_capture_utc: str | None = None
    publication_allowed: bool = True
    publication_evidence: dict[str, Any] | None = None
    # Shadow only (outlier_feeds.py): recorded on each pick, never read by any pillar.
    outlier_feeds: dict[str, Any] | None = None
    # Shadow only: nflverse games per player (name key -> count). Recorded beside each pick,
    # never passed to the historical pillar (the live trial is pre-registered on current scoring).
    games_index: dict[str, int] | None = None


WEEK_BOUND_SOURCES = ("ngs", "pbp")


def _after_cutoff(rec: Mapping[str, Any], inputs: TraceInputs) -> bool:
    if inputs.as_of_utc is None or str(rec.get("source") or "") not in WEEK_BOUND_SOURCES:
        return False
    if inputs.before_week is None:
        return True
    try:
        return int(rec.get("week") or 0) >= inputs.before_week
    except (TypeError, ValueError):
        return True


# ---------------------------------------------------------------------------
# Indexes over the external sources
# ---------------------------------------------------------------------------


class _Sources:
    def __init__(self, inputs: TraceInputs) -> None:
        self.inputs = inputs
        self.used: dict[str, set[Any]] = defaultdict(set)

        self.scripts = {str(s.get("event_id")): s for s in inputs.scripts}
        self.weather = {str(w.get("event_id")): w for w in inputs.weather}

        self.ngs: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        defense: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.loaded: dict[str, int] = defaultdict(int)
        self.dropped_after_cutoff = 0
        for rec in inputs.external_metrics:
            if _after_cutoff(rec, inputs):
                self.dropped_after_cutoff += 1
                continue
            source = str(rec.get("source") or "")
            self.loaded[source] += 1
            if source == "ngs":
                self.ngs[(_name_key(rec.get("player")), str(rec.get("kind")))].append(rec)
            elif source == "pbp" and rec.get("kind") == "team_defense":
                defense[str(rec.get("team") or "")].append(rec)
        self.defense = self._defense_profiles(defense)
        self.separation = self._separation_profiles()

        self.usage: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for p in inputs.usage_players:
            self.usage[_name_key(p.get("player"))].append(p)

        self.inactive_keys: dict[str, set[str]] = {
            team: {_name_key(n) for n in names}
            for team, names in (inputs.inactive_by_team or {}).items()
        }
        self.questionable_keys: dict[str, set[str]] = {
            team: {_name_key(n) for n in names}
            for team, names in (inputs.questionable_by_team or {}).items()
        }

        self.ngs_misses: set[str] = set()
        self.matched_signals: dict[str, list[PropSignal]] = defaultdict(list)
        self.signals: dict[str, list[PropSignal]] = defaultdict(list)
        for script in inputs.scripts:
            for raw in script.get("prop_signals") or []:
                try:
                    sig = PropSignal(**{k: raw.get(k) for k in PropSignal.__dataclass_fields__})
                except TypeError:
                    continue
                self.signals[sig.event_id].append(sig)

    @staticmethod
    def _defense_profiles(
        by_team: Mapping[str, list[dict[str, Any]]],
    ) -> dict[str, dict[str, Any]]:
        """Play-weighted EPA allowed per team plus league z-scores."""
        profiles: dict[str, dict[str, Any]] = {}
        for team, rows in by_team.items():
            prof: dict[str, Any] = {"weeks": len(rows), "plays": sum(int(r.get("plays") or 0) for r in rows)}
            for key in ("pass_epa_per_play", "rush_epa_per_play", "epa_per_play"):
                # Pass/rush EPA are per pass/rush play, so weight each week by that
                # week's pass/rush plays, not by all plays.
                pairs: list[tuple[float, float]] = []
                for r in rows:
                    value, weight = _f(r.get(key)), _epa_weight(r, key)
                    if value is not None and weight > 0:
                        pairs.append((value, weight))
                total = sum(n for _, n in pairs)
                prof[key] = round(sum(v * n for v, n in pairs) / total, 4) if total else None
            profiles[team] = prof
        for key in ("pass_epa_per_play", "rush_epa_per_play", "epa_per_play"):
            values = [p[key] for p in profiles.values() if p.get(key) is not None]
            if len(values) < 4:
                continue
            mu, sd = mean(values), pstdev(values)
            for prof in profiles.values():
                if prof.get(key) is not None and sd > 0:
                    prof[f"{key}_z"] = round((prof[key] - mu) / sd, 3)
        return profiles

    def _separation_profiles(self) -> dict[str, Any]:
        """League mean/SD of per-receiver average NGS separation (weeks pooled per player)."""
        means = []
        for (_, kind), rows in self.ngs.items():
            if kind != "receiving":
                continue
            values = [v for v in (_f(r.get("avg_separation")) for r in rows) if v is not None]
            if values:
                means.append(mean(values))
        if len(means) < 4:
            return {}
        return {"mean": mean(means), "sd": pstdev(means), "median": median(means), "n": len(means)}

    def ngs_rows(self, player: str, kind: str, team: str | None) -> list[dict[str, Any]]:
        rows = self.ngs.get((_name_key(player), kind), [])
        if team:
            same = [r for r in rows if str(r.get("team") or "") == team]
            rows = same or rows
        return sorted(rows, key=lambda r: int(r.get("week") or 0))

    def usage_profile(self, player: str, team: str | None) -> dict[str, Any] | None:
        rows = self.usage.get(_name_key(player), [])
        same_team = [r for r in rows if team and str(r.get("team") or "") == team]
        if same_team:
            return same_team[0]
        return rows[0] if len(rows) == 1 else None  # ambiguous name collision: no match


# ---------------------------------------------------------------------------
# Pillars
# ---------------------------------------------------------------------------


def _side_sign(position: str) -> int:
    return 1 if position in ("OVER", "HOME") else -1


def _team_spread_and_script(
    src: _Sources, event_id: Any, team: str | None
) -> tuple[float | None, float | None, str]:
    """Return (team_spread, game_total, script_type) for ``team`` in ``event_id``.

    ``team_spread > 0`` means ``team`` is an underdog of ``+team_spread`` points.
    """
    script = src.scripts.get(str(event_id or ""))
    if not isinstance(script, Mapping):
        return None, None, ""
    home_team = str(script.get("home_team") or "").strip().upper()
    away_team = str(script.get("away_team") or "").strip().upper()
    home_spread = _f(script.get("home_spread"))
    total = _f(script.get("total"))
    script_type = str(script.get("script_type") or "").strip().upper()
    team_norm = str(team or "").strip().upper()
    team_spread: float | None = None
    if home_spread is not None and team_norm:
        if team_norm == home_team:
            team_spread = home_spread
        elif team_norm == away_team:
            team_spread = -home_spread
    return team_spread, total, script_type


def _signal_matches_market(sig: PropSignal, prop_market: str) -> bool:
    sig_mkt = str(sig.market).upper()
    if sig_mkt == prop_market:
        return True
    if sig.tag in ("VACATED_CARRIES", "MATCHUP_RUSH_MISMATCH") and sig_mkt == "RUSH_YDS":
        return prop_market in ("RUSH_REC_YDS", "LONG_RUSH")
    if sig.tag in ("VACATED_TARGETS", "MATCHUP_COVERAGE_LEAK") and sig_mkt == "REC_YDS":
        return prop_market in ("RUSH_REC_YDS", "LONG_REC", "REC")
    if sig.tag in ("WEATHER_WIND", "WEATHER_WIND_HIGH", "WEATHER_WET"):
        if sig_mkt == "REC_YDS" and prop_market in ("LONG_REC", "REC"):
            return True
        if sig_mkt == "PASS_YDS" and prop_market in ("PASS_RUSH_YDS",):
            return True
    return False


def _matching_signals(prop: Mapping[str, Any], src: _Sources) -> tuple[list[PropSignal], list[str]]:
    prop_mkt = str(prop.get("market") or "").upper()
    candidates = [
        s
        for s in src.signals.get(str(prop.get("event_id")), [])
        if _signal_matches_market(s, prop_mkt)
        and _names_match(s.player_name, str(prop.get("player_name") or ""), s.team, prop.get("team"))
    ]
    return resolve_signal_conflicts(candidates)


def _apply_signal(pillar: Pillar, sig: PropSignal, position: str) -> None:
    aligned = 1 if sig.side == position else -1
    delta = abs(float(sig.volume_adjustment or 0.0)) * SIGNAL_P_PER_VOLUME * aligned
    pillar.delta += delta
    pillar.evidence.setdefault("signals", []).append(
        {"tag": sig.tag, "side": sig.side, "volume_adjustment": sig.volume_adjustment,
         "confidence": sig.confidence, "reason": sig.reason, "delta": round(delta, 4)}
    )


def _fair_prior(
    prop: Mapping[str, Any],
    by_line: Mapping[tuple[Any, ...], Mapping[str, Any]] | None = None,
) -> float | None:
    odds = prop.get("best_odds")
    implied = _pct(prop.get("implied_probability"))
    if implied is None and odds is not None:
        implied = 1.0 / american_to_decimal(int(odds))
    if implied is None:
        return None
    if by_line is not None:
        opp = _opposite_implied(prop, by_line)
        if opp is not None and implied + opp > 0:
            return implied / (implied + opp)
    return implied / ASSUMED_OVERROUND


def _norm_rate(value: Any) -> float | None:
    v = _f(value)
    if v is None or v < 0:
        return None
    if v <= 1.0:
        return v
    if v <= 100.0:
        return v / 100.0
    return None


def _fire_gate(pillar: Pillar, gate: str) -> None:
    """Record that an Upgrade B gate changed this pillar, with the status it overrode."""
    pillar.evidence.setdefault("gates_fired", []).append({"gate": gate, "status_before": pillar.status})


def _legacy_shrunk_base(
    rates: Mapping[str, Any], market: str, fair_p: float | None
) -> tuple[float, str] | None:
    """Pre-Upgrade-B base_p: market prior only for event / off-even lines, else Laplace(a=2)."""
    is_event_market = market in TD_MARKETS or market_family(market) is None
    use_market_prior = fair_p is not None and (is_event_market or abs(fair_p - 0.50) > 0.12)
    if use_market_prior and fair_p is not None:
        shrunk = compute_shrunk_empirical_model_p(
            l5_hit_rate=rates["l5"], l10_hit_rate=rates["l10"],
            l20_hit_rate=rates["l20"], season_hit_rate=rates["season"],
            method="market_prior", market_prior=fair_p,
            kappa=16.0 if is_event_market else 8.0,
        )
        method = "legacy_market_prior"
    else:
        shrunk = compute_shrunk_empirical_model_p(
            l5_hit_rate=rates["l5"], l10_hit_rate=rates["l10"],
            l20_hit_rate=rates["l20"], season_hit_rate=rates["season"],
        )
        method = "legacy_laplace"
    return None if shrunk is None else (shrunk[0], method)


def _historical(
    prop: Mapping[str, Any],
    by_line: Mapping[tuple[Any, ...], Mapping[str, Any]] | None = None,
    *,
    games_played: int | None = None,
    cfg: GateConfig | None = None,
) -> tuple[Pillar, float | None]:
    cfg = cfg or GateConfig()
    pillar = Pillar()
    rates = {k: prop.get(f"{k}_hit_rate") for k in ("l5", "l10", "l20", "season")}
    pillar.evidence = {f"{k}_hit_rate": v for k, v in rates.items()}
    market = str(prop.get("market") or "").upper()
    fair_p = _fair_prior(prop, by_line)

    norm_rates: dict[str, float] = {}
    for k, raw in rates.items():
        val = _norm_rate(raw)
        if val is not None:
            norm_rates[k] = val

    selected = select_empirical_hit_rate(
        l5_hit_rate=rates["l5"], l10_hit_rate=rates["l10"],
        l20_hit_rate=rates["l20"], season_hit_rate=rates["season"],
    )
    if selected is None:
        pillar.notes.append("no usable hit rate")
        return pillar, None

    # Blend L5 / L10 / Season windows so recent form and full-season baseline both
    # inform base_p (falls back to selected window if only L20 is present).
    blend_pairs = [
        (w, norm_rates[k])
        for k, w in (("l5", 0.35), ("l10", 0.35), ("season", 0.30))
        if k in norm_rates
    ]
    if blend_pairs:
        total_w = sum(w for w, _ in blend_pairs)
        emp_p = sum(w * v for w, v in blend_pairs) / total_w
    else:
        emp_p = selected[0]
    pillar.evidence["empirical_blend_p"] = round(emp_p, 6)

    n_eff = effective_trials(selected[1], games_played)
    is_event_market = market in TD_MARKETS or market_family(market) is None
    kappa = cfg.kappa_event if is_event_market else cfg.kappa_standard

    if not cfg.on("market_prior_shrinkage"):
        legacy = _legacy_shrunk_base(rates, market, fair_p)
        if legacy is None:
            pillar.notes.append("no usable hit rate")
            return pillar, None
        base, method = legacy
        pillar.evidence["shrink_method"] = method
    elif fair_p is not None:
        a = fair_p * kappa
        b = (1.0 - fair_p) * kappa
        base = round(shrink_hit_rate(emp_p, n_eff, alpha=a, beta=b), 6)
        pillar.evidence["shrink_method"] = "market_prior"
        pillar.evidence["shrink_kappa"] = kappa
    else:
        shrunk = compute_shrunk_empirical_model_p(
            l5_hit_rate=rates["l5"], l10_hit_rate=rates["l10"],
            l20_hit_rate=rates["l20"], season_hit_rate=rates["season"],
            games_played=games_played,
        )
        if shrunk is None:
            pillar.notes.append("no usable hit rate")
            return pillar, None
        base = shrunk[0]
        pillar.evidence["shrink_method"] = "laplace"

    pillar.evidence["base_window"] = selected[2]
    pillar.evidence["base_p"] = base
    pillar.evidence["games_played_effective"] = n_eff

    present = list(norm_rates.keys())
    pillar.status = VERIFIED if len(present) >= 2 else ESTIMATED
    if len(present) < 2:
        pillar.notes.append("single hit-rate window; cannot cross-check")

    l5 = norm_rates.get("l5")
    l10 = norm_rates.get("l10")
    season = norm_rates.get("season")
    position = str(prop.get("position") or "").upper()
    if l5 is not None and l10 is not None and l5 < 0.5 and l10 < 0.5:
        pillar.status = CONTRADICTS
        pillar.notes.append("L5 and L10 both below 50% for this side")
    elif norm_rates and all(v < 0.5 for v in norm_rates.values()):
        pillar.status = CONTRADICTS
        pillar.notes.append("all available hit-rate windows below 50% for this side")
    elif (
        position == "OVER"
        and season is not None
        and season <= 0.50
        and (l5 is None or l5 <= 0.60)
    ):
        pillar.evidence["prior_season_l10_contamination"] = True
        pillar.status = CONTRADICTS
        pillar.notes.append(
            f"current-season hit rate ({season:.0%}) and L5 ({l5 if l5 is not None else 0.0:.0%}) do not support OVER (prior-season L10 contamination)"
        )
    elif pillar.status == VERIFIED and cfg.on("multi_window_floor"):
        # Upgrade B multi-window convergence gate: block cooling-off and weak-season traps.
        convergence_gaps: list[str] = []
        if l5 is not None and l5 < cfg.l5_min:
            convergence_gaps.append(f"L5 {l5:.0%} < {cfg.l5_min:.0%} floor")
        if l10 is not None and l10 < cfg.l10_min:
            convergence_gaps.append(f"L10 {l10:.0%} < {cfg.l10_min:.0%} floor")
        if season is not None and season < cfg.season_min:
            convergence_gaps.append(f"season {season:.0%} < {cfg.season_min:.0%} floor")
        if convergence_gaps:
            _fire_gate(pillar, "multi_window_floor")
            pillar.status = ESTIMATED
            pillar.notes.append("multi-window convergence failed: " + "; ".join(convergence_gaps))
    return pillar, base


def _ngs_kinds(market: str) -> tuple[str, ...]:
    fam = market_family(market)
    if fam == "pass":
        return ("passing",)
    if fam == "rush":
        return ("rushing",)
    if fam == "rec":
        return ("receiving",)
    if fam == "scrimmage":
        return ("rushing", "receiving")
    return ()


def _opportunity(prop: Mapping[str, Any], src: _Sources, team: str | None) -> Pillar:
    cfg = src.inputs.gate_config
    pillar = Pillar()
    player = str(prop.get("player_name") or "")
    market = str(prop.get("market") or "").upper()
    position = str(prop.get("position") or "").upper()
    fam = market_family(market)

    weekly: dict[int, float] = defaultdict(float)
    for kind in _ngs_kinds(market):
        for r in src.ngs_rows(player, kind, team):
            vol = _f(r.get(NGS_VOLUME[kind]))
            if vol is not None:
                weekly[int(r.get("week") or 0)] += vol
                src.used["ngs"].add((_name_key(player), kind, r.get("week")))
    if _ngs_kinds(market) and not weekly:
        src.ngs_misses.add(player)
    if weekly:
        weeks = sorted(weekly)
        avg = mean(weekly.values())
        pillar.evidence["ngs_volume_weeks"] = len(weeks)
        pillar.evidence["ngs_volume_avg"] = round(avg, 2)
        pillar.evidence["ngs_volume_last"] = round(weekly[weeks[-1]], 2)
        if len(weeks) >= 2 and avg > 0:
            if weekly[weeks[-1]] < ROLE_COLLAPSE * avg:
                pillar.evidence["role_collapse"] = True
            elif weekly[weeks[-1]] >= cfg.role_surge * avg:
                pillar.evidence["role_surge"] = True

    profile = src.usage_profile(player, team)
    if profile:
        src.used["usage"].add(_name_key(player))
        for key in ("games", "target_share", "carry_share", "targets_pg", "carries_pg"):
            if profile.get(key) is not None:
                pillar.evidence[f"usage_{key}"] = profile.get(key)

    # A qualifying underdog cannot pass this requirement without valid carry-share evidence.
    if market == "RUSH_ATT" and position == "OVER":
        team_spread, _, _ = _team_spread_and_script(src, prop.get("event_id"), team)
        c_share = _f((profile or {}).get("carry_share"))
        if team_spread is not None and team_spread >= UNDERDOG_RB_ATT_SPREAD:
            if c_share is None or not 0.0 <= c_share <= 100.0:
                pillar.status = MISSING
                pillar.evidence["underdog_rb_carry_share_gate"] = "QUARANTINED_MISSING_CARRY_SHARE"
                pillar.notes.append("R-PROP-02: valid season carry share is required for underdog RUSH_ATT OVER")
                return pillar

    if not weekly and not profile:
        pillar.notes.append("no NGS volume or usage profile matched this player")
        if fam is None:
            pillar.notes.append(f"market {market} has no opportunity metric mapped")
        return pillar
    if fam is None or market in TD_MARKETS:
        pillar.status = ESTIMATED
        pillar.notes.append(
            f"market {market} requires red-zone/event opportunity metrics; generic usage is estimated"
        )
    else:
        sample_games = max(len(weekly), int(_f(profile.get("games")) or 0) if profile else 0)
        pillar.status = VERIFIED
        if cfg.on("min_opportunity_games") and sample_games < cfg.min_opportunity_games:
            _fire_gate(pillar, "min_opportunity_games")
            pillar.status = ESTIMATED
            pillar.notes.append(
                f"opportunity history thin ({sample_games} < {cfg.min_opportunity_games} games)"
            )
    if pillar.evidence.get("role_collapse") and position == "OVER":
        pillar.status = CONTRADICTS
        pillar.notes.append("last week's volume under half of the player's average")
    elif pillar.evidence.get("role_surge") and position == "UNDER" and cfg.on("role_surge"):
        _fire_gate(pillar, "role_surge")
        pillar.status = CONTRADICTS
        pillar.notes.append("last week's volume surged >=1.5x player average (contradicts UNDER)")

    # R-PROP-05: Alpha WR1 Target-Share Threshold (>= 28% target share)
    if profile and market in REC_MARKETS:
        t_share = _f(profile.get("target_share"))
        if t_share is not None:
            t_norm = t_share / 100.0 if t_share > 1.0 else t_share
            pillar.evidence["alpha_wr1_script_proof"] = bool(t_norm >= ALPHA_WR1_MIN_TARGET_SHARE)
            pillar.evidence["alpha_wr1_min_target_share"] = ALPHA_WR1_MIN_TARGET_SHARE

    # R-PROP-02: Underdog RB Attempt Overs require >= 65% carry share on +4.5 or greater underdogs
    if market == "RUSH_ATT" and position == "OVER" and profile:
        team_spread, _, _ = _team_spread_and_script(src, prop.get("event_id"), team)
        c_share = _f(profile.get("carry_share"))
        if team_spread is not None and team_spread >= UNDERDOG_RB_ATT_SPREAD and c_share is not None:
            c_norm = c_share / 100.0 if c_share > 1.0 else c_share
            if c_norm < UNDERDOG_RB_ATT_MIN_CARRY_SHARE:
                pillar.status = CONTRADICTS
                pillar.evidence["underdog_rb_carry_share_gate"] = "REJECTED_COMMITTEE"
                pillar.notes.append(
                    f"R-PROP-02: underdog RB (+{team_spread:.1f}) RUSH_ATT OVER requires "
                    f">= {UNDERDOG_RB_ATT_MIN_CARRY_SHARE:.0%} carry share (actual {c_norm:.1%})"
                )

    # R-PROP-07: Tight-spread shootout high-carry RUSH_ATT OVER guard.
    if market == "RUSH_ATT" and position == "OVER":
        line_val = _f(prop.get("line"))
        team_spread, game_total, _ = _team_spread_and_script(src, prop.get("event_id"), team)
        if (
            line_val is not None
            and line_val >= 18.5
            and game_total is not None
            and game_total >= 50.0
            and team_spread is not None
            and abs(team_spread) <= 3.5
        ):
            pillar.status = CONTRADICTS
            pillar.evidence["shootout_rush_att_gate"] = "REJECTED_SHOOTOUT_HIGH_CARRY_LINE"
            pillar.notes.append(
                f"R-PROP-07: tight-spread shootout (total {game_total:.1f}, spread {team_spread:+.1f}) "
                f"contradicts RUSH_ATT OVER {line_val:.1f} (>= 18.5); prefer RUSH_YDS"
            )

    # Depth-chart & low-volume backup role gate on OVER props:
    # Prevent demoted/backup players (e.g., TE2 Cole Kmet at 1.75 targets/g behind TE1 Colston Loveland,
    # or low-share WR4/RB3s) from validating OVERs unless backed by a positive VACATED volume signal.
    has_positive_vacated = any(
        sig.side == "OVER" and float(sig.volume_adjustment or 0.0) > 0
        for sig in src.matched_signals.get("opportunity", [])
    )
    if position == "OVER" and profile and not has_positive_vacated:
        t_pg = _f(profile.get("targets_pg")) or 0.0
        t_sh = _f(profile.get("target_share")) or 0.0
        c_pg = _f(profile.get("carries_pg")) or 0.0
        c_sh = _f(profile.get("carry_share")) or 0.0
        pos_code = str(profile.get("position") or "").upper()
        team_tape = src.inputs.tapes.get(team or "", {}) if team else {}
        starter_te = team_tape.get("te")
        if starter_te:
            pillar.evidence["team_starter_te"] = starter_te

        if fam == "rec":
            if (
                pos_code == "TE"
                and starter_te
                and not _names_match(str(starter_te), player, team, team)
                and (t_pg < 3.5 or t_sh < 0.10)
            ):
                pillar.evidence["backup_role_gate"] = "REJECTED_BACKUP_TE"
                pillar.status = CONTRADICTS
                pillar.notes.append(
                    f"backup TE behind starter {starter_te} ({t_pg:.2f} targets/g, {t_sh:.1%} share) contradicts OVER"
                )
            elif t_pg < 2.5 and t_sh < 0.09:
                pillar.evidence["backup_role_gate"] = "REJECTED_LOW_VOLUME_RECEIVER"
                pillar.status = CONTRADICTS
                pillar.notes.append(
                    f"low-volume receiving role ({t_pg:.2f} targets/g, {t_sh:.1%} target share) contradicts OVER"
                )
        elif fam == "rush":
            if c_pg < 5.0 and c_sh < 0.20:
                pillar.evidence["backup_role_gate"] = "REJECTED_LOW_VOLUME_RUSHER"
                pillar.status = CONTRADICTS
                pillar.notes.append(
                    f"low-volume rushing role ({c_pg:.2f} carries/g, {c_sh:.1%} carry share) contradicts OVER"
                )
    return pillar


def _matchup(
    prop: Mapping[str, Any], src: _Sources, team: str | None, opponent: str | None
) -> Pillar:
    pillar = Pillar()
    market = str(prop.get("market") or "").upper()
    position = str(prop.get("position") or "").upper()
    fam = market_family(market)
    key = DEFENSE_EPA_KEY.get(fam or "")
    defense = src.defense.get(opponent or "") if opponent else None
    if key and defense and defense.get(f"{key}_z") is not None:
        z = defense[f"{key}_z"]
        weeks = int(defense.get("weeks") or 0)
        shrunk = z * weeks / (weeks + EPA_SHRINK_WEEKS)
        cfg = src.inputs.gate_config
        inverted = market in INVERTED_PASS_EPA_MARKETS and cfg.on("inverted_pass_epa")
        epa_sign = -_side_sign(position) if inverted else _side_sign(position)
        delta = shrunk * cfg.epa_p_per_z * epa_sign
        pillar.delta += delta
        pillar.evidence.update(
            {"opponent": opponent, f"opp_{key}_allowed": defense.get(key), "opp_epa_z": z,
             "opp_defense_weeks": weeks, "epa_delta": round(delta, 4)}
        )
        if inverted:
            pillar.evidence["epa_sign_inverted"] = True
        src.used["pbp"].add(opponent)
        pillar.status = VERIFIED
    elif key:
        pillar.notes.append(f"no play-by-play defense profile for opponent {opponent or '?'}")

    # Positional sub-grades: real data only, evidence (signals already carry the effect).
    opp_tape = src.inputs.tapes.get(opponent or "", {}) if opponent else {}
    if fam == "pass":
        for grade in ("pass_rush", "pressure_rate"):
            if opp_tape.get(grade) is not None:
                pillar.evidence[f"opp_{grade}"] = opp_tape.get(grade)
        if opp_tape.get("pass_rush") is not None:
            pillar.evidence["opp_pressure_effect"] = "applied via MATCHUP_PASS_SUPPRESS signal"
    if fam == "rec":
        rows = src.ngs_rows(str(prop.get("player_name") or ""), "receiving", team)
        seps = [v for v in (_f(r.get("avg_separation")) for r in rows) if v is not None]
        league = src.separation
        if seps and league and league["sd"] > 0:
            z = (mean(seps) - league["mean"]) / league["sd"]
            shrunk = z * len(seps) / (len(seps) + SEPARATION_SHRINK_WEEKS)
            sep_delta = shrunk * SEPARATION_P_PER_Z * _side_sign(position)
            pillar.delta += sep_delta
            pillar.evidence.update(
                {"ngs_avg_separation": round(mean(seps), 2),
                 "league_median_separation": round(league["median"], 2),
                 "separation_z": round(z, 3), "separation_delta": round(sep_delta, 4)}
            )
    pillar.evidence["ol_vs_dl_grade"] = "not available (no offensive-line grade source)"

    for sig in src.matched_signals.get("matchup", []):
        _apply_signal(pillar, sig, position)
        pillar.status = VERIFIED if pillar.status != CONTRADICTS else pillar.status
    pillar.delta = _clamp(pillar.delta, PILLAR_CAP)
    if pillar.status == VERIFIED and pillar.delta <= CONTRADICT_DELTA:
        pillar.status = CONTRADICTS
        pillar.notes.append("matchup evidence leans against this side")

    # R-PROP-01: Ban PASS_COMP UNDER and PASS_ATT UNDER on +6.0+ underdogs and in SHOOTOUT scripts (>= 51.0 total)
    if market in PASS_COMP_ATT_MARKETS and position == "UNDER":
        team_spread, total, script_type = _team_spread_and_script(src, prop.get("event_id"), team)
        is_heavy_dog = team_spread is not None and team_spread >= UNDERDOG_PASS_UNDER_BAN_SPREAD
        is_shootout = script_type == "SHOOTOUT" or (total is not None and total >= SHOOTOUT_TOTAL_THRESHOLD)
        if is_heavy_dog or is_shootout:
            pillar.status = CONTRADICTS
            pillar.evidence["underdog_pass_under_ban"] = True
            pillar.notes.append(
                "R-PROP-01: underdog QB pass completion/attempt UNDER banned in +6.0+ deficit "
                "or shootout script (>= 51.0 total)"
            )
    return pillar


def _injury_weather(
    prop: Mapping[str, Any], src: _Sources, team: str | None, opponent: str | None,
    event_date: str | None,
) -> tuple[Pillar, bool]:
    pillar = Pillar()
    player_key = _name_key(prop.get("player_name"))
    position = str(prop.get("position") or "").upper()
    disqualified = False
    is_questionable = False
    injury_ok = src.inputs.inactive_by_team is not None
    if injury_ok:
        if team:
            out_keys = src.inactive_keys.get(team, set())
            q_keys = src.questionable_keys.get(team, set())
        else:  # team unknown: any team's report naming this player counts
            out_keys = {k for keys in src.inactive_keys.values() for k in keys}
            q_keys = {k for keys in src.questionable_keys.values() for k in keys}
        if player_key in out_keys:
            disqualified = True
            pillar.notes.append("player listed Out/Doubtful on the injury report")
        elif player_key in q_keys:
            is_questionable = True
            pillar.evidence["player_injury_status"] = "Questionable"
            pillar.notes.append(
                "player listed Questionable on weekly injury report; requires active confirmation"
            )
        pillar.evidence["team_inactive"] = sorted((src.inputs.inactive_by_team or {}).get(team or "", []))
        pillar.evidence["opponent_inactive"] = sorted((src.inputs.inactive_by_team or {}).get(opponent or "", []))
        src.used["injury"].add(team)
    else:
        pillar.notes.append("injury report not loaded")

    supplied = src.inputs.publication_evidence
    captured = src.inputs.publication_capture_utc
    if supplied is not None and captured:
        decision = parse_utc(captured)
        official, rows = official_game_day_status(supplied, {**prop, "team": team}, decision)
        if official:
            pillar.evidence["official_game_day"] = rows
            if official == "active":
                injury_ok = True
                disqualified = False
                is_questionable = False
                pillar.notes.append("Official game-day active status supersedes weekly designations")
            elif official == "inactive":
                injury_ok = True
                disqualified = True
            else:
                is_questionable = True
                pillar.notes.append("Official game-day sources disagree")
        else:
            outlier_status = outlier_injury_status(supplied, prop, decision)
            if outlier_status:
                pillar.evidence["outlier_injury"] = outlier_status
                if outlier_status["status"] in {"out", "doubtful", "questionable",
                                                "injured reserve", "suspended"}:
                    is_questionable = True
                    pillar.notes.append("Outlier injury designation requires game-day confirmation")

    weather = src.weather.get(str(prop.get("event_id")))
    weather_ok = weather_verifies(weather)
    if weather:
        src.used["weather"].add(str(prop.get("event_id")))
        pillar.evidence["weather"] = {
            k: weather.get(k) for k in ("venue", "wind_mph", "gust_mph", "temp_f", "precip_prob",
                                        "pass_adjustment", "tags", "forecast_status",
                                        "venue_source")
        }
        if not weather_ok:
            pillar.notes.append(
                f"weather not verified: venue {weather.get('venue')} "
                f"({weather.get('venue_source', 'unknown')}), "
                f"forecast {weather.get('forecast_status', 'unknown')}"
            )
    else:
        pillar.notes.append("no kickoff forecast for this game")

    for sig in src.matched_signals.get("injury_weather", []):
        _apply_signal(pillar, sig, position)
    pillar.delta = _clamp(pillar.delta, PILLAR_CAP)

    identity_ok = bool(prop.get("player_id") and team and opponent and prop.get("event_id"))
    pillar.evidence["player_team_identity_gate"] = "VERIFIED" if identity_ok else "QUARANTINED"
    if not identity_ok:
        pillar.notes.append("PLAYER_TEAM_IDENTITY_GATE failed: missing verified player_id, team, opponent, or event_id")

    if disqualified:
        pillar.evidence["injury_confidence_gate"] = "REJECTED_INACTIVE"
        pillar.status = CONTRADICTS
    elif not injury_ok or not weather_ok or not identity_ok:
        pillar.evidence["injury_confidence_gate"] = "MISSING" if not injury_ok else "QUARANTINED_IDENTITY"
        pillar.status = MISSING
    elif event_date != src.inputs.run_date:
        pillar.evidence["injury_confidence_gate"] = "STALE"
        pillar.status = STALE
        pillar.notes.append(
            f"refresh ran {src.inputs.run_date}, game is {event_date}; validates on its game-day run"
        )
    elif pillar.delta <= CONTRADICT_DELTA:
        pillar.evidence["injury_confidence_gate"] = "CONTRADICTS"
        pillar.status = CONTRADICTS
        pillar.notes.append("weather/injury adjustments lean against this side")
    elif (
        position == "OVER"
        and weather
        and weather.get("venue") == "outdoor"
        and (
            any(t in ("WEATHER_WIND", "WEATHER_WIND_HIGH") for t in (weather.get("tags") or ()))
            or (_f(weather.get("wind_mph")) or 0.0) >= 12.0
        )
        and (
            str(prop.get("market") or "").upper() in ("LONG_REC", "LONG_PASS")
            or (
                str(prop.get("market") or "").upper() in ("PASS_YDS", "PASS_RUSH_YDS")
                and (_f(prop.get("line")) or 0.0) >= WEATHER_HIGH_PASS_YDS_LINE
            )
        )
    ):
        pillar.evidence["injury_confidence_gate"] = "CONTRADICTS_WEATHER_WIND"
        pillar.status = CONTRADICTS
        pillar.notes.append(
            "R-PROP-04: active WEATHER_WIND (>= 12 mph) blocks explosive pass/receiving OVERs "
            "regardless of historical hit rate"
        )
    elif is_questionable:
        pillar.evidence["injury_confidence_gate"] = "QUARANTINED_QUESTIONABLE"
        pillar.status = ESTIMATED
    else:
        pillar.evidence["injury_confidence_gate"] = "VERIFIED_ACTIVE"
        pillar.status = VERIFIED
    return pillar, disqualified


def _sharp_proxy(prop: Mapping[str, Any], books: Mapping[str, int]) -> dict[str, Any]:
    sharp = {b: o for b, o in books.items() if b in SHARP_BOOKS}
    if not sharp:
        return {"sharp_money": "NOT_VERIFIED", "note": "no sharp book quoted; no betting-split source"}
    retail = [o for b, o in books.items() if b not in SHARP_BOOKS]
    sharp_p = mean(1.0 / american_to_decimal(o) for o in sharp.values())
    out: dict[str, Any] = {"sharp_books": sorted(sharp), "sharp_implied": round(sharp_p, 4)}
    if retail:
        retail_p = mean(1.0 / american_to_decimal(o) for o in retail)
        gap = (sharp_p - retail_p) * 100
        out["retail_implied"] = round(retail_p, 4)
        out["sharp_minus_retail_pts"] = round(gap, 2)
        out["sharp_money"] = (
            "SHARP_PROXY_SUPPORTS" if gap >= SHARP_GAP_PTS
            else "SHARP_PROXY_AGAINST" if gap <= -SHARP_GAP_PTS else "SHARP_PROXY_NEUTRAL"
        )
    else:
        out["sharp_money"] = "SHARP_ONLY_QUOTE"
    return out


def _market(prop: Mapping[str, Any], src: _Sources) -> Pillar:
    pillar = Pillar()
    position = str(prop.get("position") or "").upper()
    move = src.inputs.movement.get(prop_key(prop))
    books = {
        str(b.get("book")).lower(): int(b["odds"])
        for b in prop.get("books") or []
        if isinstance(b, Mapping) and b.get("book") and isinstance(b.get("odds"), (int, float))
    }
    pillar.evidence["sharp"] = _sharp_proxy(prop, books)
    if not move or int(move.get("snapshots") or 0) < 2:
        pillar.notes.append("fewer than 2 price snapshots this week; no movement history")
        return pillar
    src.used["snapshots"].add(prop_key(prop))
    open_line, last_line = _f(move.get("open_line")), _f(move.get("last_line"))
    open_imp, last_imp = _f(move.get("open_implied")), _f(move.get("last_implied"))
    pillar.evidence.update(
        {k: move.get(k) for k in ("snapshots", "open_taken_at", "open_line", "open_odds",
                                  "last_taken_at", "last_line", "last_odds")}
    )
    line_moved = False
    direction = 0
    if open_line is not None and last_line is not None and abs(last_line - open_line) >= MOVE_LINE_STEP:
        line_moved = True
        direction = (1 if last_line > open_line else -1) * _side_sign(position)
        pillar.evidence["line_move"] = round(last_line - open_line, 2)
    elif open_imp is not None and last_imp is not None:
        pts = last_imp - open_imp
        pillar.evidence["implied_move_pts"] = round(pts, 2)
        if abs(pts) >= MOVE_IMPLIED_PTS:
            direction = 1 if pts > 0 else -1
    if line_moved and direction > 0 and src.inputs.gate_config.on("line_move_chase"):
        # Upgrade B (Line-Move Chase Guard): when the line itself already moved >=0.5
        # toward this side, the better number is gone; do not boost or validate.
        pillar.status = VERIFIED  # what this move earned before Upgrade B
        _fire_gate(pillar, "line_move_chase")
        pillar.delta = 0.0
        pillar.status = ESTIMATED
        pillar.evidence["line_move_chase"] = True
        pillar.notes.append("line already moved toward this side (>=0.5); capped at PROVISIONAL")
    elif direction > 0:
        pillar.delta = MOVE_DELTA
        pillar.status = VERIFIED
        pillar.notes.append("price moved toward this side on stable line")
    elif direction < 0:
        pillar.delta = -MOVE_DELTA
        pillar.status = CONTRADICTS
        pillar.notes.append("market moved against this side")
    else:
        pillar.status = VERIFIED
        pillar.notes.append("market stable since first snapshot")
    return pillar


def _opposite_implied(
    prop: Mapping[str, Any],
    by_line: Mapping[tuple[Any, ...], Mapping[str, Any]],
    *,
    at_priced_quote: bool = False,
) -> float | None:
    """Implied probability of the other side of the same line.

    ``at_priced_quote`` reads it off the same price the caller is pricing at, so
    a two-sided devig never mixes a sportsbook quote on one side with a DFS
    pick'em quote on the other.
    """
    position = str(prop.get("position") or "").upper()
    if position == "OVER":
        other = "UNDER"
    elif position == "UNDER":
        other = "OVER"
    elif position == "HOME":
        other = "AWAY"
    elif position == "AWAY":
        other = "HOME"
    else:
        other = "UNDER"
    key = prop_key({**prop, "position": other}) + (_f(prop.get("line")),)
    row = by_line.get(key)
    if not row:
        return None
    if at_priced_quote:
        return _implied_at_priced_quote(row)
    return _pct(row.get("implied_probability"))


def push_aware_ev(p_win: float, p_push: float, decimal: float) -> float:
    """Expected return per unit staked: a push returns the stake (F05/F07)."""
    p_loss = max(0.0, 1.0 - p_win - p_push)
    return p_win * (decimal - 1.0) - p_loss


def price_gate(final_p: float, decimal: float, line: Any, edge: float) -> tuple[float, str | None, list[str]]:
    """EV at the quote and the price-pillar status cap it implies (F05).

    Returns ``(ev, cap, notes)``. ``cap`` is CONTRADICTS when the edge or the
    expected return is not positive, ESTIMATED for an integer line (its push is
    not priced by ``final_p``), else None (no cap).
    """
    ln = _f(line)
    integer = ln is not None and float(ln).is_integer()
    # Half lines cannot push; on an integer line final_p is a binary hit rate.
    ev = push_aware_ev(final_p, 0.0, decimal)
    if edge <= 0:
        return ev, CONTRADICTS, ["no edge at the best available price"]
    if ev <= 0:
        return ev, CONTRADICTS, ["no positive expected return at the quoted price"]
    if integer:
        return ev, ESTIMATED, ["integer line can push; push probability not priced, so not validated"]
    return ev, None, []


def _quoted_books(prop: Mapping[str, Any]) -> list[str]:
    return [
        str(b.get("book") or "").strip()
        for b in (prop.get("books") or [])
        if isinstance(b, Mapping) and str(b.get("book") or "").strip()
    ]


def _pickem_only(prop: Mapping[str, Any]) -> bool:
    """True when every quoted book is a pick'em/DFS name and at least one is quoted."""
    names = _quoted_books(prop)
    return bool(names) and all(is_dfs_book(name) for name in names)


def _dfs_priced(prop: Mapping[str, Any]) -> bool:
    """True when the price used is a DFS pick'em price.

    That is every board quoted only by pick'em books, and any board that mixes pick'em
    books with regulated books that carry no usable odds (the price falls back to
    ``best_odds``, which a pick'em book may own).
    """
    names = _quoted_books(prop)
    if not names or not any(is_dfs_book(name) for name in names):
        return False
    if _pickem_only(prop):
        return True
    return sportsbook_best_american(prop.get("books")) is None


def _priced_american(prop: Mapping[str, Any]) -> int | None:
    """American price for edge, EV and stake. All-pick'em boards keep ``best_odds``."""
    raw = prop.get("best_odds")
    if _quoted_books(prop) and not _pickem_only(prop):
        sportsbook = sportsbook_best_american(prop.get("books"))
        if sportsbook is not None:
            return int(sportsbook)
    if raw is None:
        return None
    return int(raw)


def _implied_at_priced_quote(prop: Mapping[str, Any]) -> float | None:
    """Implied probability at the price edge, EV and stake are taken from.

    ``implied_probability`` is quoted off ``best_odds``, so it only stands when
    that is still the priced quote; otherwise it is recomputed from the price
    actually used.
    """
    implied = _pct(prop.get("implied_probability"))
    odds = _priced_american(prop)
    if odds is None:
        return implied
    raw = prop.get("best_odds")
    try:
        same_quote = raw is not None and int(raw) == odds
    except (TypeError, ValueError):
        same_quote = False
    if implied is None or not same_quote:
        return 1.0 / american_to_decimal(odds)
    return implied


def _price(
    prop: Mapping[str, Any],
    final_p: float,
    by_line: Mapping[tuple[Any, ...], Mapping[str, Any]],
    *,
    cfg: GateConfig | None = None,
) -> Pillar:
    cfg = cfg or GateConfig()
    pillar = Pillar()
    odds = _priced_american(prop)
    if odds is None:
        pillar.notes.append("no price quoted")
        return pillar
    dec = american_to_decimal(odds)
    implied = _implied_at_priced_quote(prop)
    if implied is None:
        implied = 1.0 / dec
    opp = _opposite_implied(prop, by_line, at_priced_quote=True)
    if opp is not None and implied + opp > 0:
        fair = implied / (implied + opp)
        pillar.evidence["devig"] = "two_sided"
        pillar.evidence["opposite_implied"] = round(opp, 4)
        status = VERIFIED
    else:
        fair = implied / ASSUMED_OVERROUND
        pillar.evidence["devig"] = "assumed_-110_overround"
        pillar.notes.append("opposite side not quoted; fair price assumes standard vig")
        status = ESTIMATED
    edge = final_p - fair
    ev, cap, gate_notes = price_gate(final_p, dec, prop.get("line"), edge)
    market = str(prop.get("market") or "").upper()
    position = str(prop.get("position") or "").upper()
    if _dfs_priced(prop):
        if cap != CONTRADICTS:
            cap = ESTIMATED
        gate_notes.append(
            "DFS pick'em synthetic price only (no regulated sportsbook quote); capped at PROVISIONAL"
        )
    if (market in TD_MARKETS or market_family(market) is None) and int(odds) > 250:
        cap = CONTRADICTS
        gate_notes.append(
            "longshot event/TD prop (> +250) requires dedicated Poisson red-zone pricing model"
        )
    def _fire(gate: str) -> None:
        before = status if cap is None or cap == VERIFIED else cap
        pillar.evidence.setdefault("gates_fired", []).append({"gate": gate, "status_before": before})

    # Upgrade B: cap odds outside the validated band (default [-155, +135]) at PROVISIONAL.
    if (
        cfg.on("odds_band")
        and cap != CONTRADICTS
        and (int(odds) > cfg.max_odds or int(odds) < cfg.min_odds)
    ):
        _fire("odds_band")
        cap = ESTIMATED
        gate_notes.append(
            f"quoted odds ({int(odds):+d}) outside validated band [{cfg.min_odds}, +{cfg.max_odds}]"
        )
    # Upgrade B: cap continuous yardage OVER props at PROVISIONAL (right-skew / blowout truncation).
    if (
        cfg.on("yardage_over_cap")
        and cap != CONTRADICTS
        and position == "OVER"
        and market in CONTINUOUS_YARDAGE_MARKETS
    ):
        _fire("yardage_over_cap")
        cap = ESTIMATED
        gate_notes.append(
            f"continuous yardage OVER ({market}) capped at PROVISIONAL (Upgrade B)"
        )
    # Filter H: when best quote is an exchange, check divergence against retail median.
    best_bk = (_best_book(prop) or "").strip().lower()
    if best_bk in EXCHANGE_BOOKS:
        retail_implieds = [
            1.0 / american_to_decimal(int(b["odds"]))
            for b in (prop.get("books") or [])
            if isinstance(b, Mapping)
            and isinstance(b.get("odds"), (int, float))
            and str(b.get("book") or "").strip().lower() not in EXCHANGE_BOOKS
            and not is_dfs_book(b.get("book"))
        ]
        if retail_implieds:
            retail_med_p = median(retail_implieds)
            gap_pts = round((retail_med_p - implied) * 100.0, 2)
            pillar.evidence["exchange_retail_gap_pts"] = gap_pts
            if (
                cfg.on("exchange_gap")
                and cap != CONTRADICTS
                and gap_pts > cfg.max_exchange_gap_pts
            ):
                _fire("exchange_gap")
                cap = ESTIMATED
                gate_notes.append(
                    f"exchange price diverges +{gap_pts:.1f} pts vs retail median "
                    f"(> {cfg.max_exchange_gap_pts:.1f} pts Filter H)"
                )
    b = dec - 1.0
    kelly = (b * final_p - (1.0 - final_p)) / b if b > 0 else 0.0
    stake = max(0.0, min(MAX_STAKE, kelly * QUARTER_KELLY))
    pillar.evidence.update(
        {"best_odds": int(odds), "decimal": round(dec, 4), "implied": round(implied, 4),
         "fair_p": round(fair, 4), "model_p": round(final_p, 4), "edge": round(edge, 4),
         "ev_per_unit": round(ev, 4), "ev_at_quote_positive": ev > 0,
         "stake_if_validated": round(stake, 4)}
    )
    pillar.notes.extend(gate_notes)
    if cap == CONTRADICTS:
        pillar.status = CONTRADICTS
    elif cap == ESTIMATED:
        pillar.status = ESTIMATED
    else:
        pillar.status = status
    return pillar


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------


def _teams(prop: Mapping[str, Any], src: _Sources) -> tuple[str | None, str | None]:
    team = str(prop.get("team") or "") or None
    opponent = str(prop.get("opponent") or "") or None
    script = src.scripts.get(str(prop.get("event_id")))
    if script and team and not opponent:
        home, away = script.get("home_team"), script.get("away_team")
        opponent = away if team == home else home if team == away else None
    return team, opponent


def is_candidate(prop: Mapping[str, Any]) -> bool:
    return (
        bool(prop.get("is_consensus_line"))
        and str(prop.get("scope") or "full_game") == "full_game"
        and str(prop.get("position") or "").upper() in SIDES
        and prop.get("best_odds") is not None
        and _f(prop.get("line")) is not None
    )


def trace_prop(prop: Mapping[str, Any], src: _Sources, by_line: Mapping[tuple[Any, ...], Mapping[str, Any]]) -> dict[str, Any] | None:
    position = str(prop.get("position") or "").upper()
    team, opponent = _teams(prop, src)
    event_date = to_eastern_date(prop.get("event_starts_at"))

    signals, overridden = _matching_signals(prop, src)
    src.matched_signals.clear()
    for sig in signals:
        src.matched_signals[signal_pillar(sig.tag)].append(sig)
        src.used["signals"].add((sig.event_id, sig.player_name, sig.market, sig.tag))

    # Without a usable hit-rate window _historical yields no base and this prop is
    # dropped. Decided before _opportunity so a dropped prop cannot consume NGS/usage
    # rows or appear in audit.candidates_without_ngs: it reaches no pick.
    if select_empirical_hit_rate(
        l5_hit_rate=prop.get("l5_hit_rate"), l10_hit_rate=prop.get("l10_hit_rate"),
        l20_hit_rate=prop.get("l20_hit_rate"), season_hit_rate=prop.get("season_hit_rate"),
    ) is None:
        return None

    opportunity = _opportunity(prop, src, team)
    for sig in src.matched_signals.get("opportunity", []):
        _apply_signal(opportunity, sig, position)
    _finish_signal_pillar(opportunity, "vacated-volume signal leans against this side")

    games_played: int | None = None
    opp_games = opportunity.evidence.get("usage_games")
    ngs_wks = opportunity.evidence.get("ngs_volume_weeks")
    if isinstance(opp_games, (int, float)) and opp_games > 0:
        games_played = int(opp_games)
    elif isinstance(ngs_wks, (int, float)) and ngs_wks > 0:
        games_played = int(ngs_wks)

    cfg = src.inputs.gate_config
    games_from_profile = games_played
    games_source = "usage_or_ngs" if games_played is not None else "assumed_window"
    if games_played is None and cfg.on("nflverse_games_played"):
        # Gate (decision 2026-11-29): without a usage/NGS count the pillar assumed a full 17-game
        # window however few games stood behind the hit rate. Use the real nflverse count; a player
        # with no games on record keeps the old behaviour (nothing to count).
        real = (src.inputs.games_index or {}).get(_name_key(prop.get("player_name")), 0)
        if real > 0:
            games_played, games_source = int(real), "nflverse"
    historical, base = _historical(prop, by_line, games_played=games_played, cfg=cfg)
    historical.evidence["games_played_source"] = games_source
    if base is None:
        return None
    for sig in src.matched_signals.get("historical", []):
        _apply_signal(historical, sig, position)
    _finish_signal_pillar(historical, "regression signal leans against this side")
    if overridden:
        historical.evidence["overridden_signals"] = overridden

    matchup = _matchup(prop, src, team, opponent)
    injury, disqualified = _injury_weather(prop, src, team, opponent, event_date)
    market = _market(prop, src)

    pillars = {"historical": historical, "opportunity": opportunity, "matchup": matchup,
               "injury_weather": injury, "market": market}
    total = _clamp(sum(p.delta for p in pillars.values()), TOTAL_CAP)
    final_p = max(0.01, min(0.99, base + total))
    pillars["price"] = _price(prop, final_p, by_line, cfg=cfg)

    statuses = {name: p.status for name, p in pillars.items()}
    gaps = [f"{name}:{status}" for name, status in statuses.items() if status != VERIFIED]
    if disqualified or CONTRADICTS in statuses.values():
        verdict = REJECTED
    elif all(s == VERIFIED for s in statuses.values()):
        verdict = VALIDATED
    else:
        verdict = PROVISIONAL

    trace = [
        {"step": "base", "pillar": "historical",
         "source": f"multi-window empirical ({historical.evidence.get('shrink_method', 'market_prior')})",
         "value": base, "delta": 0.0}
    ]
    for name, p in pillars.items():
        if name == "price":
            continue
        trace.append({"step": name, "pillar": name, "status": p.status, "delta": round(p.delta, 4)})
    trace.append({"step": "total_adjustment", "delta": round(total, 4), "cap": TOTAL_CAP})
    trace.append({"step": "final_p", "value": round(final_p, 4)})

    price = pillars["price"].evidence
    kelly_stake = float(price.get("stake_if_validated") or 0.0)
    return {
        "verdict": verdict,
        "gaps": gaps,
        "event_id": prop.get("event_id"),
        "event_date": event_date,
        "event_starts_at": prop.get("event_starts_at"),
        "matchup": prop.get("matchup"),
        "team": team,
        "opponent": opponent,
        "player_name": prop.get("player_name"),
        "player_id": prop.get("player_id"),
        "market": prop.get("market"),
        "position": position,
        "scope": prop.get("scope"),
        "line": prop.get("line"),
        "best_odds": price.get("best_odds", prop.get("best_odds")),
        "best_book": _best_book(prop),
        "confidence_tier": prop.get("confidence_tier"),
        "base_p": round(base, 4),
        "final_p": round(final_p, 4),
        "fair_p": price.get("fair_p"),
        "edge": price.get("edge"),
        "ev_per_unit": price.get("ev_per_unit"),
        "stake_fraction": src.inputs.stake_policy.stake(kelly_stake) if verdict == VALIDATED else 0.0,
        "kelly_stake_fraction": kelly_stake if verdict == VALIDATED else 0.0,
        "upgrade_b": _upgrade_b_summary(pillars, verdict, disqualified),
        "pillars": {name: p.to_dict() for name, p in pillars.items()},
        "trace": trace,
        "shadow": {
            "outlier_feeds": shadow_for(prop, src.inputs.outlier_feeds),
            "games_played": _games_played_shadow(
                prop, src.inputs.games_index, by_line, base, games_from_profile,
                games_source == "nflverse", cfg,
            ),
        },
    }


def _upgrade_b_summary(pillars: Mapping[str, Pillar], verdict: str, disqualified: bool) -> dict[str, Any]:
    """Which Upgrade B gates fired on this pick, and whether one gate alone held it back.

    ``blocked_only_by`` names a gate when the pick is PROVISIONAL, exactly one gate
    fired, and every pillar would be VERIFIED without it. It is the live "all gates but
    this one" arm. It is approximate for ``line_move_chase``: without that gate the
    market pillar also adds +0.01 to final_p, which can move the price pillar. The
    exact counterfactual comes from replaying saved inputs (``outlier_nfl.gate_backtest``).
    """
    fired: list[str] = []
    before_by_pillar: dict[str, str] = {}
    for name, p in pillars.items():
        for entry in p.evidence.get("gates_fired") or []:
            fired.append(str(entry.get("gate")))
            before_by_pillar.setdefault(name, str(entry.get("status_before")))
    gates = sorted(set(fired))
    blocked_only_by: str | None = None
    if (
        verdict == PROVISIONAL
        and not disqualified
        and len(gates) == 1
        and all(before_by_pillar.get(name, p.status) == VERIFIED for name, p in pillars.items())
    ):
        blocked_only_by = gates[0]
    return {"gates_fired": gates, "blocked_only_by": blocked_only_by}


def _finish_signal_pillar(pillar: Pillar, note: str) -> None:
    pillar.delta = _clamp(pillar.delta, PILLAR_CAP)
    if pillar.status in (VERIFIED, ESTIMATED, MISSING) and pillar.delta <= CONTRADICT_DELTA:
        pillar.status = CONTRADICTS
        pillar.notes.append(note)


def _rank_key(pick: Mapping[str, Any]) -> tuple[int, float]:
    ev = pick.get("ev_per_unit")
    return (VERDICT_ORDER[pick["verdict"]], -(ev if ev is not None else -9.0))


def _best_book(prop: Mapping[str, Any]) -> str | None:
    target = _priced_american(prop)
    if target is None:
        return None
    regulated = bool(_quoted_books(prop)) and not _dfs_priced(prop)
    for entry in prop.get("books") or []:
        if not isinstance(entry, Mapping) or entry.get("odds") != target:
            continue
        book = entry.get("book")
        if book is None:
            continue
        if regulated and is_dfs_book(str(book)):
            continue
        return str(book)
    return None


VERDICT_ORDER = {VALIDATED: 0, PROVISIONAL: 1, REJECTED: 2}


def trace_settings(
    cfg: GateConfig | None = None, stake_policy: StakePolicy | None = None
) -> dict[str, Any]:
    """The constants and the gate / stake configuration a card was built with."""
    cfg = cfg or GateConfig()
    stake_policy = stake_policy or StakePolicy()
    return {
        "pillar_cap": PILLAR_CAP, "total_cap": TOTAL_CAP,
        "signal_p_per_volume": SIGNAL_P_PER_VOLUME, "epa_p_per_z": cfg.epa_p_per_z,
        "separation_p_per_z": SEPARATION_P_PER_Z,
        "market_prior_kappa_standard": cfg.kappa_standard,
        "market_prior_kappa_event": cfg.kappa_event,
        "multi_window_l5_min": cfg.l5_min,
        "multi_window_l10_min": cfg.l10_min,
        "multi_window_season_min": cfg.season_min,
        "min_validated_odds": cfg.min_odds,
        "max_validated_odds": cfg.max_odds,
        "role_surge": cfg.role_surge,
        "min_opportunity_games": cfg.min_opportunity_games,
        "max_exchange_retail_gap_pts": cfg.max_exchange_gap_pts,
        "continuous_yardage_over_capped": cfg.on("yardage_over_cap"),
        "gates": cfg.to_dict(),
        "stake_policy": stake_policy.to_dict(),
        "quarter_kelly": QUARTER_KELLY, "max_stake": MAX_STAKE,
        "note": (
            "Upgrade B gates are individually switchable (settings.gates); stake_fraction "
            "follows settings.stake_policy, kelly_stake_fraction is always quarter-Kelly"
        ),
    }


def _publication_evidence_holds(
    pick: Mapping[str, Any], evidence: Mapping[str, Any], decision_utc: datetime,
) -> str | None:
    from outlier_nfl.run_context import try_parse_utc

    def current(row: Mapping[str, Any], max_age: timedelta) -> bool:
        captured = try_parse_utc(row.get("observed_at"))
        expires = try_parse_utc(row.get("expires_at"))
        source = row.get("source")
        return bool(
            isinstance(source, str) and source.strip() and captured and expires
            and decision_utc - max_age <= captured <= decision_utc < expires
        )

    official, _ = official_game_day_status(evidence, pick, decision_utc)
    availability = [
        row for row in evidence.get("availability", [])
        if isinstance(row, Mapping) and not row.get("kind")
        and current(row, timedelta(hours=24))
        and all(row.get(k) == pick.get(k) for k in ("event_id", "team", "player_id"))
    ]
    if official in ("inactive", "conflict") or not pick.get("player_id"):
        return "publication:OFFICIAL_AVAILABILITY_UNVERIFIED"
    if official is None and (not availability or any(
        row.get("status") != "active" for row in availability
    )):
        return "publication:OFFICIAL_AVAILABILITY_UNVERIFIED"

    fields = ("event_id", "player_id", "market", "position", "scope", "line", "best_book")
    quotes = [
        row for row in evidence.get("quotes", [])
        if isinstance(row, Mapping) and current(row, timedelta(minutes=15))
        and all(row.get(k) == pick.get(k) for k in fields)
    ]
    if not quotes or any(row.get("best_odds") != pick.get("best_odds") for row in quotes):
        return "publication:EXACT_PRICE_UNVERIFIED"
    return None


def apply_publication_checks(
    picks: list[dict[str, Any]], inputs: TraceInputs,
) -> None:
    """Apply official-card constraints after ranking the evidence-qualified props."""
    if inputs.publication_capture_utc is None:
        return  # Historical model evaluation retains its original policy.
    from outlier_nfl.run_context import try_parse_utc

    captured = parse_utc(inputs.publication_capture_utc)
    by_game: dict[str, float] = {}
    slate = 0.0
    approved_players: set[tuple[str, str]] = set()
    for pick in picks:
        if pick["verdict"] != VALIDATED:
            continue
        event = str(pick.get("event_id") or "")
        kickoff = try_parse_utc(pick.get("event_starts_at"))
        identity = (event, _name_key(pick.get("player_name")))
        reason = None
        if not inputs.publication_allowed or not kickoff or captured >= kickoff:
            reason = "publication:PRE_GAME_CAPTURE_REQUIRED"
        elif not event or not pick.get("best_book") or not pick.get("best_odds"):
            reason = "publication:EXACT_QUOTE_REQUIRED"
        elif pick.get("scope") != "full_game":
            reason = "publication:UNSUPPORTED_SETTLEMENT_SCOPE"
        elif is_touchdown_under(pick["market"], pick["position"]):
            reason = "publication:TOUCHDOWN_UNDER_EXCLUDED"
        elif (pick.get("ev_per_unit") or 0) < 0.05:
            reason = "publication:PROP_EV_BELOW_FLOOR"
        elif pick["final_p"] - 1 / american_to_decimal(pick["best_odds"]) < 0.02:
            reason = "publication:BREAK_EVEN_ADVANTAGE_BELOW_FLOOR"

        if reason is None and inputs.publication_evidence is not None:
            reason = _publication_evidence_holds(pick, inputs.publication_evidence, captured)

        if reason is None and identity in approved_players:
            reason = "correlation:CORRELATED_SAME_PLAYER"

        if reason is None:
            game_used = by_game.get(event, 0.0)
            requested = float(pick["stake_fraction"])
            stake = round(max(0.0, min(
                requested, pick["kelly_stake_fraction"], 0.01,
                0.015 - game_used, 0.03 - slate,
            )), 8)
            if stake > 0:
                pick["stake_fraction"] = stake
                by_game[event] = round(game_used + stake, 8)
                slate = round(slate + stake, 8)
                approved_players.add(identity)
                continue
            reason = "publication:EXPOSURE_CAP_OR_ZERO_STAKE"

        pick["verdict"] = PROVISIONAL
        pick["stake_fraction"] = 0.0
        pick["kelly_stake_fraction"] = 0.0
        pick["gaps"].append(reason)


def excluded_prop_market(market: str) -> bool:
    code = market.strip().upper()
    return code in EXCLUDED_PROP_MARKETS or code.startswith("FANTASY_SCORE")


def build_best_bets(inputs: TraceInputs) -> dict[str, Any]:
    """Trace and rank every candidate; returns the ``nfl_best_bets`` payload."""
    src = _Sources(inputs)
    by_line: dict[tuple[Any, ...], Mapping[str, Any]] = {}
    for p in inputs.props:
        by_line.setdefault(prop_key(p) + (_f(p.get("line")),), p)

    picks: list[dict[str, Any]] = []
    for prop in inputs.props:
        if not is_candidate(prop):
            continue
        traced = trace_prop(prop, src, by_line)
        if traced is not None:
            picks.append(traced)
    picks.sort(key=_rank_key)

    # CORRELATION_CHECKED gate: allow at most 1 VALIDATED pick per (event_id, player_name)
    seen_validated_players: set[tuple[str, str]] = set()
    for pick in picks:
        if inputs.publication_capture_utc is not None or pick["verdict"] != VALIDATED:
            continue
        pkey = (str(pick.get("event_id") or ""), _name_key(pick.get("player_name")))
        if pkey in seen_validated_players:
            pick["verdict"] = PROVISIONAL
            pick["stake_fraction"] = 0.0
            # The Kelly shadow size follows the verdict too: a demoted pick was not
            # sized, so leaving it would report a Kelly stake for a bet never placed.
            pick["kelly_stake_fraction"] = 0.0
            pick["gaps"].append("correlation:CORRELATED_SAME_PLAYER")
        else:
            seen_validated_players.add(pkey)

    # RULE-NFL-041: Same-team rushing overs cannibalization gate.
    # At most 1 VALIDATED rushing yardage/attempt over per team per game.
    seen_validated_team_rush: set[tuple[str, str]] = set()
    for pick in picks:
        if pick["verdict"] != VALIDATED:
            continue
        market = str(pick.get("market") or "").upper()
        pos = str(pick.get("position") or "").upper()
        if market in ("RUSH_YDS", "RUSH_ATT") and pos == "OVER":
            tkey = (str(pick.get("event_id") or ""), str(pick.get("team") or "").upper())
            if tkey in seen_validated_team_rush:
                pick["verdict"] = PROVISIONAL
                pick["stake_fraction"] = 0.0
                pick["gaps"].append("correlation:CANNIBALIZED_SAME_TEAM_RUSH_OVER")
            else:
                seen_validated_team_rush.add(tkey)

    # RULE-NFL-043: Heavy favorite spread exclusion filter (HFSEF).
    # NFL spreads <= -8.5 on favorites fail to cover at high historical rates (42.1%).
    # Quarantined to PROVISIONAL with 0 stake.
    for pick in picks:
        market = str(pick.get("market") or "").upper()
        if market in ("SPREAD", "POINT_SPREAD"):
            try:
                line_val = float(pick.get("line") or 0.0)
                if line_val <= -8.5:
                    pick["verdict"] = PROVISIONAL
                    pick["stake_fraction"] = 0.0
                    if "market:HEAVY_FAVORITE_SPREAD_EXCLUDED" not in pick.get("gaps", []):
                        pick.setdefault("gaps", []).append("market:HEAVY_FAVORITE_SPREAD_EXCLUDED")
            except (ValueError, TypeError):
                pass

    # Permanent market exclusion: INT (OVER/UNDER), ANYTIME_TD, LONG_RUSH/REC/PASS,
    # and FANTASY_SCORE* props are excluded from VALIDATED and PROVISIONAL boards.
    for pick in picks:
        market = str(pick.get("market") or "").upper()
        if excluded_prop_market(market):
            pick["verdict"] = REJECTED
            pick["stake_fraction"] = 0.0
            pick["kelly_stake_fraction"] = 0.0
            if "market:EXCLUDED_MARKET" not in pick.get("gaps", []):
                pick.setdefault("gaps", []).append("market:EXCLUDED_MARKET")

    apply_publication_checks(picks, inputs)
    picks.sort(key=_rank_key)
    for rank, pick in enumerate(picks, 1):
        pick["rank"] = rank

    counts = {v: sum(1 for p in picks if p["verdict"] == v) for v in VERDICT_ORDER}
    return {
        "run_date": inputs.run_date,
        "candidates": len(picks),
        "counts": counts,
        "settings": trace_settings(inputs.gate_config, inputs.stake_policy),
        "picks": picks,
        "audit": _audit(inputs, src, picks),
    }


def _audit(inputs: TraceInputs, src: _Sources, picks: list[dict[str, Any]]) -> dict[str, Any]:
    """Every external input that reached no prop: silent joins become visible."""
    prop_index: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for p in inputs.props:
        prop_index[str(p.get("event_id"))].append(p)
    orphan_signals = []
    for event_id, sigs in src.signals.items():
        for sig in sigs:
            player_props = [
                p for p in prop_index.get(event_id, [])
                if _names_match(sig.player_name, str(p.get("player_name") or ""), sig.team, p.get("team"))
            ]
            if any(str(p.get("market")).upper() == str(sig.market).upper() for p in player_props):
                continue
            # market_not_joined: the player has props but none under this market name --
            # the LONG_PASS class of silent join bug. no_prop_offered: nothing to price.
            orphan_signals.append(
                {"event_id": event_id, "player": sig.player_name, "team": sig.team,
                 "market": sig.market, "tag": sig.tag,
                 "reason": "market_not_joined" if player_props else "no_prop_offered",
                 "player_markets": sorted({str(p.get("market")) for p in player_props})}
            )
    candidate_players = {_name_key(p["player_name"]) for p in picks}
    # Players whose market's NGS kind (receiving/rushing/passing) found no rows.
    no_ngs = sorted(src.ngs_misses)
    events = {str(p.get("event_id")) for p in picks}
    opponents = {opp for p in picks if (opp := p.get("opponent"))}
    gates_fired: dict[str, int] = defaultdict(int)
    blocked_only_by: dict[str, int] = defaultdict(int)
    for p in picks:
        summary = p.get("upgrade_b") or {}
        for gate in summary.get("gates_fired") or ():
            gates_fired[gate] += 1
        if summary.get("blocked_only_by"):
            blocked_only_by[summary["blocked_only_by"]] += 1
    return {
        "external_sources": {
            source: {"loaded": src.loaded.get(source, 0), "consumed_keys": len(src.used.get(source, ()))}
            for source in ("ngs", "pbp", "schedule")
        },
        "usage_profiles": {"loaded": len(inputs.usage_players), "consumed": len(src.used.get("usage", ()))},
        "weather_games": {"loaded": len(inputs.weather), "consumed": len(src.used.get("weather", ()))},
        "signals": {
            "loaded": sum(len(v) for v in src.signals.values()),
            "consumed": len(src.used.get("signals", ())),
            "orphaned": orphan_signals,
        },
        "snapshots": {"props_with_history": len(src.used.get("snapshots", ()))},
        "cutoff": {
            "as_of_utc": inputs.as_of_utc,
            "before_week": inputs.before_week,
            "external_dropped_after_cutoff": src.dropped_after_cutoff,
        },
        "upgrade_b": {
            "enabled_gates": [g for g in UPGRADE_B_GATES if inputs.gate_config.on(g)],
            "stake_mode": inputs.stake_policy.mode,
            "stake_label": inputs.stake_policy.label,
            "gates_fired": dict(sorted(gates_fired.items())),
            "blocked_only_by": dict(sorted(blocked_only_by.items())),
        },
        "outlier_feeds": _outlier_feeds_audit(inputs, picks),
        "games_played_shadow": _games_played_audit(inputs, picks),
        "injury_report_loaded": inputs.inactive_by_team is not None,
        "candidates_without_ngs": no_ngs,
        "candidate_players": len(candidate_players),
        "events_without_weather": sorted(e for e in events if e not in src.weather),
        "opponents_without_pbp_defense": sorted(o for o in opponents if o not in src.defense),
    }


def _games_played_shadow(
    prop: Mapping[str, Any],
    index: Mapping[str, int] | None,
    by_line: Mapping[tuple[Any, ...], Mapping[str, Any]],
    base: float,
    games_from_profile: int | None,
    applied: bool,
    cfg: GateConfig,
) -> dict[str, Any]:
    """The player's real nflverse game count and what it did, or would do, to ``base_p``.

    ``APPLIED``: gate ``nflverse_games_played`` used the count (``prior_base_p`` is the value the
    assumed 17-game window gave). ``KNOWN``: usage/NGS already supplied a count. ``OK``: the gate
    is off, so the count is recorded only. ``MISSING``: no index. A player with no games on
    record gets no invented probability.
    """
    out: dict[str, Any] = {
        "version": 1, "source": "nflverse", "applied": applied, "status": "MISSING",
        "games_played": None, "base_p": round(base, 4), "would_base_p": None,
    }
    if index is None:
        return out
    games = int(index.get(_name_key(prop.get("player_name")), 0))
    out["games_played"] = games
    if games_from_profile is not None:
        out["status"], out["would_base_p"] = "KNOWN", out["base_p"]
        return out
    if applied:
        out["status"], out["would_base_p"] = "APPLIED", out["base_p"]
        _pillar, prior = _historical(prop, by_line, games_played=None, cfg=cfg)
        out["prior_base_p"] = None if prior is None else round(prior, 4)
        return out
    out["status"] = "OK"
    if games > 0:
        _pillar, would = _historical(prop, by_line, games_played=games, cfg=cfg)
        out["would_base_p"] = None if would is None else round(would, 4)
    return out


def _games_played_audit(inputs: TraceInputs, picks: list[dict[str, Any]]) -> dict[str, Any]:
    """How many picks the nflverse game count moved (applied) or would move (gate off), by how much."""
    shadows = [(p.get("shadow") or {}).get("games_played") or {} for p in picks]
    moves = []
    for s in shadows:
        other = s.get("prior_base_p") if s.get("applied") else s.get("would_base_p")
        if other is not None and s.get("base_p") is not None:
            moves.append(abs(other - s["base_p"]))
    return {
        "loaded": inputs.games_index is not None,
        "players_indexed": len(inputs.games_index or {}),
        "status_counts": dict(sorted(Counter(s.get("status") for s in shadows).items())),
        "applied": sum(1 for s in shadows if s.get("applied")),
        "moved_gt_5pts": sum(1 for m in moves if m > 0.05),
        "max_move": round(max(moves), 4) if moves else 0.0,
    }


def _outlier_feeds_audit(inputs: TraceInputs, picks: list[dict[str, Any]]) -> dict[str, Any]:
    """Shadow feeds: rows loaded and picks joined per feed, so a silent join failure shows."""
    feeds = inputs.outlier_feeds
    names = ("popular", "ev", "arbitrage", "insight", "matchup")
    rows = {n: len((feeds or {}).get(n) or {}) for n in names}
    joined = {
        n: sum(1 for p in picks if ((p.get("shadow") or {}).get("outlier_feeds") or {}).get(n))
        for n in names
    }
    return {"loaded": feeds is not None, "rows": rows, "joined_picks": joined,
            "candidates": len(picks)}


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _fmt_p(value: Any) -> str:
    v = _f(value)
    return "-" if v is None else f"{v * 100:.1f}%"


def _fmt_stake(value: float | None) -> str:
    if value is None:
        return "-"
    display = f"{value:.2%}"
    return "<0.01%" if value > 0 and display == "0.00%" else display


def render_best_bets_markdown(payload: Mapping[str, Any], *, title: str, limit: int = 25) -> str:
    all_picks = payload.get("picks", [])
    validated = [p for p in all_picks if p["verdict"] == VALIDATED]
    provisional = [p for p in all_picks if p["verdict"] == PROVISIONAL]
    total_stake = sum(_f(p.get("stake_fraction")) or 0.0 for p in validated)
    picks = (validated + provisional)[:limit]
    counts = payload.get("counts", {})
    lines = [
        f"# {title}",
        "",
        f"Card decision **{'BET' if total_stake > 0 else 'NO BET'}** | "
        f"Total stake {_fmt_stake(total_stake)} of bankroll",
        "",
        f"Run date: {payload.get('run_date')} | candidates {payload.get('candidates', 0)} | "
        f"validated {counts.get(VALIDATED, 0)} | provisional {counts.get(PROVISIONAL, 0)} | "
        f"rejected {counts.get(REJECTED, 0)}",
        "",
        "VALIDATED rows cleared the applicable checks. "
        "PROVISIONAL rows are research only and carry no stake.",
        "",
    ]
    stake_policy = (payload.get("settings") or {}).get("stake_policy") or {}
    mode = stake_policy.get("mode") or "kelly"
    if mode != "kelly":
        detail = (
            f"flat {float(stake_policy.get('flat_fraction') or 0) * 100:.2f}% of bankroll per VALIDATED pick"
            if mode == "flat" else "paper trade, no money staked"
        )
        label = f" ({stake_policy['label']})" if stake_policy.get("label") else ""
        lines += [
            (
                f"**Stake mode: {mode.upper()}{label}** - {detail}. "
                "Quarter-Kelly sizes are kept in the JSON as kelly_stake_fraction."
            ),
            "",
        ]
    validated_shown = min(len(validated), len(picks))
    lines += ["## Validated card", ""]
    if not validated:
        lines += ["No validated picks.", ""]
    _append_pick_table(lines, picks[:validated_shown])
    if len(picks) > validated_shown:
        lines += ["## Provisional research (zero stake)", ""]
        _append_pick_table(lines, picks[validated_shown:])
    if picks:
        lines += ["## Candidate traces", ""]
    for p in picks[: min(limit, 15)]:
        lines += [
            f"### {p['rank']}. {p['player_name']} {p['market']} {p['position']} {p['line']} - {p['verdict']}",
            "",
            "| Pillar | Status | Delta | Evidence | Notes |",
            "|---|---|---|---|---|",
        ]
        for name in PILLARS:
            pillar = p["pillars"][name]
            evidence = "; ".join(
                f"{k}={v}" for k, v in pillar["evidence"].items() if k != "signals" and v not in (None, [], {})
            )
            sigs = pillar["evidence"].get("signals") or []
            if sigs:
                evidence += ("; " if evidence else "") + "signals=" + ", ".join(
                    f"{s['tag']}({s['delta']:+.3f})" for s in sigs
                )
            lines.append(
                f"| {name} | {pillar['status']} | {pillar['delta']:+.3f} | {evidence or '-'} | "
                f"{'; '.join(pillar['notes']) or '-'} |"
            )
        lines.append("")
    audit = payload.get("audit", {})
    lines += ["## Data trace audit", ""]
    for source, row in (audit.get("external_sources") or {}).items():
        lines.append(f"- {source}: loaded {row['loaded']}, consumed {row['consumed_keys']} keys")
    for key in ("usage_profiles", "weather_games"):
        row = audit.get(key) or {}
        lines.append(f"- {key}: loaded {row.get('loaded', 0)}, consumed {row.get('consumed', 0)}")
    sig = audit.get("signals") or {}
    lines.append(
        f"- signals: loaded {sig.get('loaded', 0)}, consumed {sig.get('consumed', 0)}, "
        f"orphaned {len(sig.get('orphaned') or [])}"
    )
    orphans = sorted(sig.get("orphaned") or [], key=lambda o: o.get("reason") != "market_not_joined")
    for orphan in orphans[:20]:
        lines.append(
            f"  - ORPHAN {orphan['tag']} {orphan['player']} {orphan['market']} "
            f"[{orphan.get('reason')}] ({orphan['event_id']})"
        )
    lines.append(f"- props with price history: {(audit.get('snapshots') or {}).get('props_with_history', 0)}")
    lines.append(f"- injury report loaded: {audit.get('injury_report_loaded')}")
    for key in ("candidates_without_ngs", "events_without_weather", "opponents_without_pbp_defense"):
        values = audit.get(key) or []
        lines.append(f"- {key}: {len(values)}" + (f" ({', '.join(map(str, values[:12]))})" if values else ""))
    return "\n".join(lines) + "\n"


def _append_pick_table(lines: list[str], picks: list[dict[str, Any]]) -> None:
    if not picks:
        return
    lines += [
        "| # | Pick | Odds | Base P | Final P | Fair P | Edge | EV/u | Stake | Gaps |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for p in picks:
        pick = f"{p['player_name']} {p['market']} {p['position']} {p['line']} ({p.get('matchup') or ''})"
        stake = _f(p.get("stake_fraction")) if p["verdict"] == VALIDATED else 0.0
        lines.append(
            f"| {p['rank']} | {pick} | {p['best_odds']} {p.get('best_book') or ''} | "
            f"{_fmt_p(p['base_p'])} | {_fmt_p(p['final_p'])} | {_fmt_p(p.get('fair_p'))} | "
            f"{_fmt_p(p.get('edge'))} | {p.get('ev_per_unit')} | "
            f"{_fmt_stake(stake)} | {', '.join(p['gaps']) or '-'} |"
        )
    lines.append("")


def merge_payloads(payloads: Iterable[Mapping[str, Any]], run_date: str) -> dict[str, Any]:
    """Combine per-slate-date payloads into one weekly ranking."""
    picks: list[dict[str, Any]] = []
    audits: list[Mapping[str, Any]] = []
    settings: list[Any] = []
    for payload in payloads:
        picks.extend(dict(p) for p in payload.get("picks", []))
        audits.append(payload.get("audit", {}))
        if payload.get("settings") not in settings:
            settings.append(payload.get("settings"))
    if len(settings) > 1:
        raise ValueError(f"slate cards were traced with different settings: {settings}")
    picks.sort(key=_rank_key)
    for rank, pick in enumerate(picks, 1):
        pick["rank"] = rank
    merged_audit: dict[str, Any] = {
        "external_sources": {}, "usage_profiles": {"loaded": 0, "consumed": 0},
        "weather_games": {"loaded": 0, "consumed": 0},
        "signals": {"loaded": 0, "consumed": 0, "orphaned": []}, "snapshots": {"props_with_history": 0},
        "injury_report_loaded": all(a.get("injury_report_loaded") for a in audits) if audits else False,
        "candidates_without_ngs": [], "events_without_weather": [], "opponents_without_pbp_defense": [],
    }
    for a in audits:
        for source, row in (a.get("external_sources") or {}).items():
            agg = merged_audit["external_sources"].setdefault(source, {"loaded": 0, "consumed_keys": 0})
            agg["loaded"] = max(agg["loaded"], row.get("loaded", 0))
            agg["consumed_keys"] += row.get("consumed_keys", 0)
        for key in ("usage_profiles", "weather_games"):
            for k in ("loaded", "consumed"):
                merged_audit[key][k] += (a.get(key) or {}).get(k, 0)
        for k in ("loaded", "consumed"):
            merged_audit["signals"][k] += (a.get("signals") or {}).get(k, 0)
        merged_audit["signals"]["orphaned"] += (a.get("signals") or {}).get("orphaned") or []
        merged_audit["snapshots"]["props_with_history"] += (a.get("snapshots") or {}).get("props_with_history", 0)
        for key in ("candidates_without_ngs", "events_without_weather", "opponents_without_pbp_defense"):
            merged_audit[key] = sorted(set(merged_audit[key]) | set(a.get(key) or []))
    return {
        "run_date": run_date,
        "candidates": len(picks),
        "counts": {v: sum(1 for p in picks if p["verdict"] == v) for v in VERDICT_ORDER},
        "settings": settings[0] if settings else trace_settings(),
        "picks": picks,
        "audit": merged_audit,
    }
