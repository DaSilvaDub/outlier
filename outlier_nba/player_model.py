"""Pregame, conditional-on-playing player moments. Never supplies stakes or picks."""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from statistics import mean, variance

import numpy as np

from outlier_nba.identity import name_key
from outlier_nba.ingest.player_logs import PlayerGame

MARKETS = ("PTS", "REB", "AST", "3PM")
MIN_GAMES = 3


@dataclass
class Sample:
    games: list
    profile: object
    exposure: float
    rates: np.ndarray
    minutes: float


def _samples(logs, profiles, day):
    grouped: defaultdict[tuple[str, str], dict[str, PlayerGame]] = defaultdict(dict)
    ids = defaultdict(set)
    latest: dict[str, PlayerGame] = {}
    cutoff = (date.fromisoformat(day) - timedelta(days=21)).isoformat()
    for g in logs:
        if g.game_date >= day or not g.minutes or g.minutes <= 0:
            continue
        identity = (g.team, name_key(g.name))
        ids[identity].add(g.player_id)
        grouped[identity][g.game_id] = g
        if g.player_id not in latest or g.game_date > latest[g.player_id].game_date:
            latest[g.player_id] = g
    samples = []
    for (team, key), history in sorted(grouped.items()):
        games = sorted(history.values(), key=lambda g: g.game_date)[-30:]
        last = games[-1]
        if (
            len(games) < MIN_GAMES
            or len(ids[team, key]) != 1
            or last.game_date < cutoff
            or latest[last.player_id].team != team
        ):
            continue
        profile = profiles.get(team, {}).get(key)
        if profiles.get(team) and not profile:
            continue  # no longer on the CTG roster or ambiguous
        minutes = mean(g.minutes for g in games[-5:])
        if profile:
            minutes = 0.65 * minutes + 0.35 * profile.player.mpg
        exposure = sum(g.minutes * (g.possessions or 100) / 100 for g in games)
        totals = np.sum([[g.pts, g.reb, g.ast, g.fg3m] for g in games], axis=0)
        samples.append(Sample(games, profile, exposure, totals / exposure, min(minutes, 48)))
    return samples


def _features(profile):
    """Separate like-named statistics by source and view, retaining each numeric measure."""
    features = {"role.mpg": profile.player.mpg, "role.usage": profile.player.usage}
    for prefix, tables in (("player", profile.views), ("lineup", profile.lineups)):
        for view, metrics in tables.items():
            for field, value in metrics.items():
                if value is not None and isfinite(value):
                    features[f"{prefix}.{view}.{field}"] = value
    return features


def _priors(samples):
    """Fit a multi-response ridge prior across current players, leaving each target out."""
    eligible = [s for s in samples if s.profile and s.exposure >= 40]
    if len(eligible) < 12:
        return {}, []
    rows = [_features(s.profile) for s in eligible]
    columns = sorted(set().union(*rows))
    x = np.array([[row.get(k, np.nan) for k in columns] for row in rows], dtype=float)
    scale = np.nanstd(x, axis=0)
    keep = (scale > 1e-8) & (np.isfinite(x).sum(axis=0) >= 5)
    if not keep.any():
        return {}, []
    x = x[:, keep]
    center = np.nanmean(x, axis=0)
    x = np.nan_to_num((x - center) / scale[keep]).clip(-3, 3)
    # Equalize the aggregate penalty as the number of exported fields changes.
    kernel = x @ x.T / x.shape[1] + 1.0
    inverse = np.linalg.solve(kernel + np.eye(len(rows)), np.eye(len(rows)))
    y = np.stack([s.rates for s in eligible])
    predictions = y - (inverse @ y) / np.diag(inverse)[:, None]
    priors = {id(s): p.clip(0) for s, p in zip(eligible, predictions)}
    # Short rotations can use the fitted prior without training on noisy per-minute rates.
    short = [s for s in samples if s.profile and s.exposure < 40]
    if short:
        features = [_features(s.profile) for s in short]
        raw = np.array([[row.get(k, np.nan) for k in columns] for row in features])
        z = np.nan_to_num((raw[:, keep] - center) / scale[keep]).clip(-3, 3)
        fitted = (z @ x.T / x.shape[1] + 1.0) @ (inverse @ y)
        priors.update({id(s): p.clip(0) for s, p in zip(short, fitted)})
    return priors, [
        k for k, used in zip(columns, keep) if used
    ]


def project(result, logs, profiles):
    samples = _samples(logs, profiles, result.day)
    priors, columns = _priors(samples)
    rows = []
    for game in result.projections:
        if game.started:
            continue
        for team, notes in ((game.home, game.injuries_home), (game.away, game.injuries_away)):
            statuses = defaultdict(set)
            for note in notes:
                statuses[name_key(note.player)].add(note.status)
            for sample in samples:
                history = sample.games
                last = history[-1]
                if last.team != team:
                    continue
                status = statuses[name_key(last.name)]
                if any(
                    s.lower() in {"out", "inactive", "suspended", "out for season"} for s in status
                ):
                    continue
                profile = sample.profile
                rates = sample.rates
                if id(sample) in priors:
                    weight = 100 / (100 + sample.exposure)
                    rates = rates * (1 - weight) + priors[id(sample)] * weight
                elif profile:
                    # Low-coverage fallback. Usage measures possessions finished, not rebounds.
                    usage = np.clip(profile.player.usage / 20, 0.5, 1.5)
                    rates = rates * np.array([0.9 + 0.1 * usage, 1, 1, 0.9 + 0.1 * usage])
                stats = {}
                for market, attr, rate in zip(MARKETS, ("pts", "reb", "ast", "fg3m"), rates):
                    observed = [getattr(g, attr) for g in history]
                    mu = float(rate * sample.minutes * game.poss / 100)
                    # Shrink noisy historical variance/mean ratios toward Poisson dispersion.
                    dispersion = ((len(history) - 1) * variance(observed) + 5) / (
                        (len(history) - 1) * mean(observed) + 5
                    )
                    stats[market] = {"mean": round(mu, 4), "variance": round(mu * dispersion, 4)}
                rows.append(
                    dict(
                        event_id=game.event_id,
                        team=team,
                        player=last.name,
                        espn_id=last.player_id,
                        games=len(history),
                        last_game=last.game_date,
                        minutes=round(sample.minutes, 2),
                        possessions=round(game.poss, 2),
                        status=sorted(status),
                        stats=stats,
                        ctg_as_of=profile.as_of if profile else None,
                    ctg_sources=dict(getattr(profile, "source_dates", {})),
                        usage=profile.player.usage if profile else None,
                        player_views=sorted(profile.views) if profile else [],
                        lineup_views=sorted(profile.lineups) if profile else [],
                        method="ridge" if id(sample) in priors else "role" if profile else "logs",
                    )
                )
    return {
        "status": "shadow" if rows else "no_eligible_players",
        "rows": rows,
        "ridge_features": columns,
        "log_rows": len(logs),
    }


def build_player_report(result, cache_dir):
    from outlier_nba.ingest import ctg_hub, ctg_views, player_logs

    logs = player_logs.load_player_logs(cache_dir, result.day)
    profiles = {}
    warning = None
    if logs:
        try:
            profiles = ctg_views.load_profiles(ctg_hub.nba_root(), result.day, as_of=result.run_utc)
        except (OSError, ValueError) as exc:
            logging.warning("CTG player views unavailable: %s", exc)
            warning = type(exc).__name__
    report = project(result, logs, profiles)
    report["ctg_error"] = warning
    return report


def render_players(report):
    if not report:
        return []
    lines = ["## Player projections (research only)", ""]
    if not report["rows"]:
        return lines + [f"No projections available (`{report['status']}`).", ""]
    lines += [
        "Conditional on playing. Each cell shows mean / variance. No prop bets or stakes.",
        "CTG coverage shows player views out of 15 and lineup views out of 9.",
        "",
        "| Team | Player | Status | Games | Min | CTG | Method | PTS | REB | AST | 3PM |",
        "|---|---|---|---:|---:|---|---|---:|---:|---:|---:|",
    ]
    for row in report["rows"]:
        cells = [
            row["team"],
            row["player"],
            ", ".join(row["status"]) or "Unlisted",
            str(row["games"]),
            f"{row['minutes']:.1f}",
            f"{len(row['player_views'])}/15, {len(row['lineup_views'])}/9",
            row["method"],
        ]
        for market in MARKETS:
            stat = row["stats"][market]
            cells.append(f"{stat['mean']:.2f} / {stat['variance']:.2f}")
        lines.append("| " + " | ".join(cells) + " |")
    return lines + [""]
