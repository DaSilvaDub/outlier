"""Backtest of the CTG on/off injury signal against who actually played.

The shadow signal (``ingest/ctg_onoff.py``) claims: when a player sits, his team's net rating moves
by ``-shrunk_on_off_diff * minute_share``. This module asks whether that holds in games already
played. For every game it rebuilds, from information known *before tip-off*:

* who was absent: a rotation player who played one of the team's last few games, still with this
  team, and has no minutes tonight (ESPN lists only dressed players, so a missing row counts);
* the signal: ``-diff * minute_share`` summed over the absent players, home minus away;
* a baseline: each team's shrunk average margin over its earlier games, plus home court.

It then regresses the home margin on the baseline and the signal. A calibrated signal has a slope
near 1 (points per 100 possessions is close to points per game). A slope near 0 means the signal
adds nothing; the confidence interval says which of those the data can tell apart.

Point-in-time safety: the default ``diff_source="prior"`` uses last season's on/off table only, so
no game being predicted leaks into its own signal. ``"snapshot"`` uses today's table, which already
contains these games; it is an optimistic upper bound and is labelled as such in the output.

Read-only: nothing here writes the hub, the box store, or any pick.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import structlog

from outlier_nba.identity import name_key
from outlier_nba.ingest import ctg_onoff

logger = structlog.get_logger("outlier_nba.backtest_onoff")

RATING_SHRINK_GAMES = 10.0  # a team's average margin is shrunk like m / (m + 10)
MIN_PRIOR_GAMES = 5  # both teams need this many earlier games before a game is scored
FRESH_WINDOW = 3  # absent = played one of the last N team games but not tonight
GAME_MINUTES = 48.0
BACK_TO_BACK = timedelta(hours=30)


@dataclass(frozen=True)
class AbsenceRule:
    """What counts as an injury-type absence. ``STRICT`` is the default, ``LOOSE`` the first cut."""

    min_mpg: float  # rotation player: average minutes over the team's earlier games
    skip_back_to_back: bool  # rest is common on the second night, so count no absences then
    skip_coach_decision: bool  # a dressed player marked COACH'S DECISION was healthy


STRICT = AbsenceRule(min_mpg=15.0, skip_back_to_back=True, skip_coach_decision=True)
LOOSE = AbsenceRule(min_mpg=9.6, skip_back_to_back=False, skip_coach_decision=False)
RULES = {"strict": STRICT, "loose": LOOSE}
DIFF_SOURCES = ("prior", "snapshot")


@dataclass(frozen=True)
class TeamGame:
    game_id: str
    start_utc: str
    team: str
    opp: str
    home: bool
    points: int
    opp_points: int
    minutes: Mapping[str, float]  # athlete_id -> minutes, only players who played
    names: Mapping[str, str]  # athlete_id -> display name
    benched: frozenset[str] = frozenset()  # dressed, did not play, reason COACH'S DECISION


@dataclass(frozen=True)
class Absence:
    athlete_id: str
    name: str
    share: float
    value: float | None  # shrunk on/off diff; None when the player has no on/off row

    @property
    def impact(self) -> float:
        return 0.0 if self.value is None else -self.value * self.share


@dataclass(frozen=True)
class GameObs:
    game_id: str
    start_utc: str
    home: str
    away: str
    margin: float  # home points minus away points
    rating_diff: float  # home baseline minus away baseline, before this game
    home_absent: tuple[Absence, ...] = ()
    away_absent: tuple[Absence, ...] = ()

    @property
    def signal_diff(self) -> float:
        home = sum(a.impact for a in self.home_absent)
        return float(home - sum(a.impact for a in self.away_absent))

    @property
    def minutes_lost_diff(self) -> float:
        """Share of a game's minutes sitting out, home minus away; the no-CTG control."""
        home = sum(a.share for a in self.home_absent)
        return float(home - sum(a.share for a in self.away_absent))

    @property
    def n_absent(self) -> int:
        return len(self.home_absent) + len(self.away_absent)


# ------------------------------------------------------------------ data in


def load_team_games(db_path: Path, season: str) -> list[TeamGame]:
    """One ``TeamGame`` per team per game from the ESPN player box store, oldest first."""
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT game_id, start_utc, home, away, team, athlete_id, name, played, minutes, pts,"
            " reason "
            "FROM player_games WHERE season = ? AND season_type = 2 ORDER BY start_utc, game_id",
            (season,),
        ).fetchall()
    finally:
        conn.close()
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for game_id, start, home, away, team, aid, name, played, minutes, pts, reason in rows:
        g = grouped.setdefault(
            (game_id, team),
            {"start": start, "home": home, "away": away, "pts": 0, "min": {}, "names": {}, "cd": set()},
        )
        g["pts"] += int(pts or 0)
        g["names"][aid] = name
        if played and minutes:
            g["min"][aid] = float(minutes)
        elif not played and "COACH" in (reason or "").upper():
            g["cd"].add(aid)
    out = []
    for (game_id, team), g in grouped.items():
        opp = g["away"] if team == g["home"] else g["home"]
        other = grouped.get((game_id, opp))
        if other is None:
            continue  # a box with only one team's players cannot give a margin
        out.append(
            TeamGame(
                game_id, g["start"], team, opp, team == g["home"], g["pts"], other["pts"],
                g["min"], g["names"], frozenset(g["cd"]),
            )
        )  # fmt: skip
    return sorted(out, key=lambda t: (t.start_utc, t.game_id, not t.home))


def _load_rows(paths: Mapping[str, Path]) -> dict[str, ctg_onoff.OnOffRow]:
    best: dict[str, ctg_onoff.OnOffRow] = {}
    for path in paths.values():
        try:
            rows = ctg_onoff.load_onoff(path)
        except ctg_onoff.OnOffRejected:
            continue
        for r in rows:  # a traded player is on two team pages: keep the larger sample
            if r.key not in best or r.minutes > best[r.key].minutes:
                best[r.key] = r
    return best


def prior_season_diffs(root: Path) -> dict[str, float]:
    """name_key -> last season's on/off diff, shrunk toward zero. Safe for any current game."""
    return {
        k: ctg_onoff.shrunk_diff(r.minutes, r.diff)
        for k, r in _load_rows(ctg_onoff.find_prior_onoff_files(root)).items()
    }


def snapshot_diffs(root: Path, *, as_of: Any = None) -> dict[str, float]:
    """name_key -> today's diff blended with last season's. Includes the games being tested."""
    cur = _load_rows(ctg_onoff.find_onoff_files(root, as_of=as_of))
    prior = _load_rows(ctg_onoff.find_prior_onoff_files(root))
    out = {k: ctg_onoff.shrunk_diff(r.minutes, r.diff) for k, r in prior.items()}
    for k, r in cur.items():
        p = prior.get(k)
        out[k] = ctg_onoff.blended_diff(
            r.minutes, r.diff, p.minutes if p else 0.0, p.diff if p else None
        )
    return out


# ------------------------------------------------------------------ observations


@dataclass
class _TeamState:
    games: int = 0
    margin_sum: float = 0.0
    minutes: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    recent: deque[set[str]] = field(default_factory=lambda: deque(maxlen=FRESH_WINDOW))
    last_start: datetime | None = None

    def rating(self) -> float:
        return self.margin_sum / (self.games + RATING_SHRINK_GAMES)


def _absences(
    state: _TeamState,
    game: TeamGame,
    last_team: Mapping[str, str],
    names: Mapping[str, str],
    diffs: Mapping[str, float],
    rule: AbsenceRule,
) -> tuple[Absence, ...]:
    if rule.skip_back_to_back and state.last_start is not None:
        if datetime.fromisoformat(game.start_utc) - state.last_start < BACK_TO_BACK:
            return ()
    recent = set().union(*state.recent) if state.recent else set()
    found = []
    for aid in sorted(recent):
        if aid in game.minutes or last_team.get(aid) != game.team:
            continue
        if rule.skip_coach_decision and aid in game.benched:
            continue
        share = state.minutes[aid] / (GAME_MINUTES * state.games)
        if share * GAME_MINUTES < rule.min_mpg:
            continue
        name = names.get(aid, "")
        found.append(Absence(aid, name, share, diffs.get(name_key(name)) if name else None))
    return tuple(found)


def build_observations(
    team_games: Sequence[TeamGame],
    diffs: Mapping[str, float],
    rule: AbsenceRule = STRICT,
) -> list[GameObs]:
    """Score every game from the games before it; see the module note for the definitions."""
    states: dict[str, _TeamState] = defaultdict(_TeamState)
    last_team: dict[str, str] = {}
    names: dict[str, str] = {}
    by_game: dict[str, dict[bool, TeamGame]] = defaultdict(dict)
    order: list[str] = []
    for tg in team_games:
        if tg.game_id not in by_game:
            order.append(tg.game_id)
        by_game[tg.game_id][tg.home] = tg
    obs: list[GameObs] = []
    for gid in order:
        pair = by_game[gid]
        if True not in pair or False not in pair:
            continue
        home, away = pair[True], pair[False]
        for tg in (home, away):
            names.update(tg.names)
        hs, as_ = states[home.team], states[away.team]
        if min(hs.games, as_.games) >= MIN_PRIOR_GAMES:
            obs.append(
                GameObs(
                    gid, home.start_utc, home.team, away.team,
                    float(home.points - home.opp_points), hs.rating() - as_.rating(),
                    _absences(hs, home, last_team, names, diffs, rule),
                    _absences(as_, away, last_team, names, diffs, rule),
                )
            )  # fmt: skip
        for tg in (home, away):  # update only after both teams were scored
            st = states[tg.team]
            st.games += 1
            st.margin_sum += tg.points - tg.opp_points
            st.recent.append(set(tg.minutes))
            st.last_start = datetime.fromisoformat(tg.start_utc)
            for aid, m in tg.minutes.items():
                st.minutes[aid] += m
                last_team[aid] = tg.team
    return obs


# ------------------------------------------------------------------ statistics


def _ols(y: np.ndarray, x: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """Coefficients, HC1 robust standard errors, R^2."""
    n, k = x.shape
    xtx_inv = np.linalg.pinv(x.T @ x)
    beta = xtx_inv @ x.T @ y
    resid = y - x @ beta
    meat = x.T @ (x * (resid**2)[:, None])
    cov = xtx_inv @ meat @ xtx_inv * (n / max(n - k, 1))
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - float((resid**2).sum()) / ss_tot if ss_tot > 0 else 0.0
    return beta, np.sqrt(np.clip(np.diag(cov), 0.0, None)), r2


def _fit(y: np.ndarray, cols: Sequence[np.ndarray], names: Sequence[str]) -> dict[str, Any]:
    x = np.column_stack([np.ones(len(y)), *cols])
    beta, se, r2 = _ols(y, x)
    terms = {}
    for label, b, s in zip(["intercept", *names], beta, se, strict=True):
        terms[label] = {
            "coef": float(b), "se": float(s),
            "ci95": [float(b - 1.96 * s), float(b + 1.96 * s)],
        }  # fmt: skip
    return {"r2": r2, "terms": terms}


def _bin_row(label: str, resid: np.ndarray, signal: np.ndarray) -> dict[str, Any]:
    n = len(resid)
    return {
        "bin": label,
        "games": int(n),
        "mean_signal": float(signal.mean()),
        "mean_residual_margin": float(resid.mean()),
        "se_residual": float(resid.std(ddof=1) / np.sqrt(n)) if n > 1 else None,
    }


def _bins(resid: np.ndarray, signal: np.ndarray, n_bins: int = 4) -> list[dict[str, Any]]:
    """Mean residual margin against mean signal: zero-signal games, then quantile bins."""
    rows = []
    zero = signal == 0
    if zero.any():
        rows.append(_bin_row("no absence signal", resid[zero], signal[zero]))
    idx = np.flatnonzero(~zero)
    if len(idx) >= n_bins * 3:
        ranked = idx[np.argsort(signal[idx])]
        for i, chunk in enumerate(np.array_split(ranked, n_bins), start=1):
            rows.append(_bin_row(f"signal quartile {i}", resid[chunk], signal[chunk]))
    elif len(idx):
        rows.append(_bin_row("with absence signal", resid[idx], signal[idx]))
    return rows


def evaluate(obs: Sequence[GameObs]) -> dict[str, Any]:
    """Regress the home margin on the baseline and the signal; see the module note."""
    if len(obs) < 30:
        return {"games": len(obs), "error": "too few scored games to fit"}
    y = np.array([o.margin for o in obs])
    rd = np.array([o.rating_diff for o in obs])
    sd = np.array([o.signal_diff for o in obs])
    ml = np.array([o.minutes_lost_diff for o in obs])
    base = _fit(y, [rd], ["rating_diff"])
    resid = y - (base["terms"]["intercept"]["coef"] + base["terms"]["rating_diff"]["coef"] * rd)
    signal_fit = _fit(y, [rd, sd], ["rating_diff", "signal_diff"])
    control_fit = _fit(y, [rd, ml, sd], ["rating_diff", "minutes_lost_diff", "signal_diff"])
    slope = signal_fit["terms"]["signal_diff"]
    lo, hi = slope["ci95"]
    absences = [a for o in obs for a in (*o.home_absent, *o.away_absent)]
    return {
        "games": len(obs),
        "games_with_absence": sum(1 for o in obs if o.n_absent),
        "absences": len(absences),
        "absences_without_on_off_row": sum(1 for a in absences if a.value is None),
        "baseline": base,
        "with_signal": signal_fit,
        "with_signal_and_minutes_control": control_fit,
        "signal_slope": slope["coef"],
        "slope_ci95": [lo, hi],
        "ci_includes_zero": bool(lo <= 0 <= hi),
        "ci_includes_one": bool(lo <= 1 <= hi),
        "calibration_bins": _bins(resid, sd),
        "residual_sd": float(resid.std(ddof=1)),
    }


def verdict(result: Mapping[str, Any]) -> str:
    """Plain-language reading of the slope; deliberately conservative about small samples."""
    if "error" in result:
        return f"Not enough data: {result['games']} scored games."
    lo, hi = result["slope_ci95"]
    slope = result["signal_slope"]
    span = f"slope {slope:.2f} (95% CI {lo:.2f} to {hi:.2f})"
    zero, one = result["ci_includes_zero"], result["ci_includes_one"]
    if zero and one:
        return f"Inconclusive: {span} cannot be told from 0 (no effect) or 1 (calibrated)."
    if zero:
        return f"No detectable effect: {span} includes 0 and excludes 1; the signal looks overstated."
    if one:
        return f"Supported: {span} excludes 0 and is compatible with a calibrated 1."
    return f"Miscalibrated but real: {span} excludes both 0 and 1; rescale before using it."


def run_backtest(
    db_path: Path, season: str, diffs: Mapping[str, float], *, diff_source: str = "prior", rule: str = "strict"
) -> dict[str, Any]:
    """Load the box store, score every game, and return the evaluation with its verdict."""
    obs = build_observations(load_team_games(db_path, season), diffs, RULES[rule])
    result = evaluate(obs)
    result.update(
        season=season,
        diff_source=diff_source,
        absence_rule=rule,
        leaky=diff_source == "snapshot",
        diffs_loaded=len(diffs),
        verdict=verdict(result),
    )
    logger.info("onoff_backtest", season=season, games=result["games"], source=diff_source)
    return result
