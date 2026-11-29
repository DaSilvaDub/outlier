"""Join CTG team game logs to ESPN games (Eastern date +/- 1, team pair, both final scores).

CTG numbers are garbage-time filtered and use CTG's own possession definition, so they are only
ever joined by identity (who played whom, when, and the final score) and never blended with ESPN
efficiency. Orientation (which side was home) always comes from ESPN: CTG's ``vs.``/``@`` marker
is missing in the old layout and CTG never marks neutral sites.

Two guards live here because the importer cannot see them:

* A log is trusted only if at least ``MIN_MATCH_SHARE`` of its rows match an ESPN game. The
  importer rejects a file whose claimed team appears as its own opponent, but early in a season
  a file holding another team's games can pass that test. Match share closes the gap. All rows of
  a flagged team are withheld, including the ones that happened to match.
* When both teams' logs exist for a game, they describe the same possessions, so the home
  offense must equal the away defense (and vice versa) within ``CROSS_TOL`` points per 100.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from outlier_nba.ingest.ctg import CTGGame
from outlier_nba.ingest.espn import GameRow
from outlier_nba.ratings.possessions import ET

CROSS_TOL = 0.15  # pts/100: two logs of one game must describe the same possessions
MIN_MATCH_SHARE = 0.95  # a team's log below this share of ESPN-matching rows is mislabeled
DATE_TOL_DAYS = 1

_PairKey = frozenset[str]
_Index = dict[_PairKey, list[GameRow]]


@dataclass(frozen=True)
class Reconciled:
    """``alt_eff`` maps ESPN game_id -> (home off/100, away off/100) on CTG's definition."""

    alt_eff: dict[str, tuple[float, float]]
    counts: Counter[str] = field(default_factory=Counter)
    team_share: dict[str, float] = field(default_factory=dict)
    flagged_teams: frozenset[str] = frozenset()


def _eastern_date(game: GameRow) -> date:
    return game.start_utc.astimezone(ET).date()


def _index(espn: Sequence[GameRow]) -> _Index:
    out: _Index = {}
    for g in espn:
        out.setdefault(frozenset((g.home, g.away)), []).append(g)
    return out


def _is_complete(log: CTGGame) -> bool:
    return log.off_pp100 is not None and log.def_pp100 is not None


def _scores_agree(game: GameRow, log: CTGGame) -> bool:
    if game.home == log.team:
        return (game.home_pts, game.away_pts) == (log.team_pts, log.opp_pts)
    return (game.home_pts, game.away_pts) == (log.opp_pts, log.team_pts)


def _match_one(log: CTGGame, index: _Index) -> tuple[str, GameRow | None]:
    """``("matched", game)``, ``("score_mismatch", None)`` or ``("unmatched", None)``."""
    near = [
        g
        for g in index.get(frozenset((log.team, log.opp)), [])
        if abs((_eastern_date(g) - log.game_date).days) <= DATE_TOL_DAYS
    ]
    hits = [g for g in near if _scores_agree(g, log)]
    if len(hits) == 1:
        return "matched", hits[0]
    return ("score_mismatch" if near and not hits else "unmatched"), None


def _team_shares(outcomes: Sequence[tuple[CTGGame, str]]) -> dict[str, float]:
    total: Counter[str] = Counter()
    ok: Counter[str] = Counter()
    for log, status in outcomes:
        total[log.team] += 1
        ok[log.team] += status == "matched"
    return {t: ok[t] / n for t, n in total.items()}


_Eff = tuple[float, float]  # (offense/100, defense/100) from one team's log


def _pair_efficiency(home: _Eff | None, away: _Eff | None) -> _Eff | None:
    """Home and away offense/100, or ``None`` when two logs disagree on the same possessions."""
    if home is not None and away is not None:
        if abs(home[0] - away[1]) > CROSS_TOL or abs(away[0] - home[1]) > CROSS_TOL:
            return None
        return home[0], away[0]
    if home is not None:  # only the home log: the away offense is the home defense
        return home[0], home[1]
    if away is not None:
        return away[1], away[0]
    return None


def _eff(log: CTGGame | None) -> _Eff | None:
    if log is None or log.off_pp100 is None or log.def_pp100 is None:
        return None
    return float(log.off_pp100), float(log.def_pp100)


def reconcile(logs: Sequence[CTGGame], espn: Sequence[GameRow]) -> Reconciled:
    """Join ``logs`` to ``espn`` by date, team pair and both scores; withhold untrusted teams."""
    index = _index(espn)
    counts: Counter[str] = Counter()
    outcomes: list[tuple[CTGGame, str]] = []
    joined: list[tuple[CTGGame, GameRow]] = []
    for log in logs:
        if not _is_complete(log):
            counts["incomplete"] += 1
            continue
        status, game = _match_one(log, index)
        outcomes.append((log, status))
        counts[status if status != "matched" else "log_rows_matched"] += 1
        if game is not None:
            joined.append((log, game))
    shares = _team_shares(outcomes)
    flagged = frozenset(t for t, s in shares.items() if s < MIN_MATCH_SHARE)
    counts["excluded_flagged"] = sum(1 for log, _ in outcomes if log.team in flagged)
    games_seen: dict[str, dict[str, CTGGame]] = {}
    for log, game in joined:
        if log.team not in flagged:
            games_seen.setdefault(game.game_id, {})[log.team] = log
    by_id = {g.game_id: g for g in espn}
    alt: dict[str, tuple[float, float]] = {}
    for gid, sides in games_seen.items():
        game = by_id[gid]
        pair = _pair_efficiency(_eff(sides.get(game.home)), _eff(sides.get(game.away)))
        if pair is None:
            counts["cross_check_fail"] += 1
            continue
        alt[gid] = pair
        counts["matched"] += 1
    return Reconciled(alt, counts, shares, flagged)
