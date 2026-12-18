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
from outlier_nba.surge_scanner import render_l3_surges, scan_player_surges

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


def _l5_player_stats(history: list[PlayerGame], stats: dict[str, dict[str, float]]) -> dict:
    """Compute Last-5-Game PRA/PR/PA floors, safest alt combo, and notable trends."""
    l5 = history[-5:]
    n = len(l5)
    mins = [g.minutes for g in l5]
    pras = [g.pts + g.reb + g.ast for g in l5]
    prs = [g.pts + g.reb for g in l5]
    pas = [g.pts + g.ast for g in l5]

    proj_pts = stats["PTS"]["mean"]
    proj_reb = stats["REB"]["mean"]
    proj_ast = stats["AST"]["mean"]
    proj_pra = round(proj_pts + proj_reb + proj_ast, 1)
    proj_pr = round(proj_pts + proj_reb, 1)
    proj_pa = round(proj_pts + proj_ast, 1)

    candidates = [
        ("PRA", min(pras) - 0.5, proj_pra),
        ("PR", min(prs) - 0.5, proj_pr),
        ("PA", min(pas) - 0.5, proj_pa),
    ]
    valid = [c for c in candidates if c[1] >= 0.5]
    best = max(valid or candidates, key=lambda c: c[2] - c[1])
    # The printed line is clamped to 0.5, so it can sit above the L5 minimum when a
    # game scored 0 in that combo. Count the games that actually clear the printed
    # line instead of asserting n/n.
    best_line = max(best[1], 0.5)
    best_observed = {"PRA": pras, "PR": prs, "PA": pas}[best[0]]
    best_hits = sum(1 for value in best_observed if value > best_line)
    safest_combo = f"{best[0]} {best_line:.1f}+ ({best_hits}/{n} L{n})"

    trends: list[str] = []
    prior = history[:-5]
    if len(prior) >= 3:
        l5_ppg = mean(g.pts for g in l5)
        pr_ppg = mean(g.pts for g in prior)
        l5_mpg = mean(mins)
        pr_mpg = mean(g.minutes for g in prior)
        l5_rpg = mean(g.reb for g in l5)
        pr_rpg = mean(g.reb for g in prior)
        l5_apg = mean(g.ast for g in l5)
        pr_apg = mean(g.ast for g in prior)
        if l5_ppg - pr_ppg >= 3.5:
            trends.append(f"scoring surge (+{l5_ppg - pr_ppg:.1f} PPG L5)")
        elif l5_ppg - pr_ppg <= -3.5:
            trends.append(f"scoring slump ({l5_ppg - pr_ppg:.1f} PPG L5)")
        if l5_mpg - pr_mpg >= 4.0:
            trends.append(f"minutes up (+{l5_mpg - pr_mpg:.1f} MPG L5)")
        elif l5_mpg - pr_mpg <= -4.0:
            trends.append(f"minutes down ({l5_mpg - pr_mpg:.1f} MPG L5)")
        if l5_rpg - pr_rpg >= 2.0:
            trends.append(f"rebounding surge (+{l5_rpg - pr_rpg:.1f} RPG L5)")
        if l5_apg - pr_apg >= 2.0:
            trends.append(f"playmaking surge (+{l5_apg - pr_apg:.1f} APG L5)")

    return {
        "n": n,
        "min_lo": round(min(mins), 1),
        "min_hi": round(max(mins), 1),
        "min_avg": round(mean(mins), 1),
        "pts_avg": round(mean(g.pts for g in l5), 1),
        "reb_avg": round(mean(g.reb for g in l5), 1),
        "ast_avg": round(mean(g.ast for g in l5), 1),
        "pra": pras,
        "pra_min": min(pras),
        "pra_avg": round(mean(pras), 1),
        "pr": prs,
        "pr_min": min(prs),
        "pr_avg": round(mean(prs), 1),
        "pa": pas,
        "pa_min": min(pas),
        "pa_avg": round(mean(pas), 1),
        "proj_pra": proj_pra,
        "proj_pr": proj_pr,
        "proj_pa": proj_pa,
        "safest_combo": safest_combo,
        "trends": trends,
    }


def _team_l5_trends(result, logs, rows) -> list[dict]:
    """Build Past-5-Game & CTG assessment with notable team and player trends."""
    by_team_games: defaultdict[str, dict[str, dict]] = defaultdict(dict)
    for g in logs:
        if g.game_date >= result.day or not g.minutes or g.minutes <= 0:
            continue
        entry = by_team_games[g.team].setdefault(
            g.game_id, {"date": g.game_date, "pts": 0, "poss": []}
        )
        entry["pts"] += g.pts
        if g.possessions is not None:
            entry["poss"].append(g.possessions)

    ratings = getattr(result, "ratings", None) or {}
    out: list[dict] = []
    for game in result.projections:
        if game.started:
            continue
        for team, opp, notes in (
            (game.away, game.home, game.injuries_away),
            (game.home, game.away, game.injuries_home),
        ):
            t_games = sorted(
                by_team_games.get(team, {}).values(), key=lambda x: x["date"], reverse=True
            )[:5]
            t_rows = [r for r in rows if r["event_id"] == game.event_id and r["team"] == team]
            poss_vals = [mean(x["poss"]) for x in t_games if x["poss"]]
            avg_poss = round(mean(poss_vals), 1) if poss_vals else None
            avg_pts = round(mean(x["pts"] for x in t_games), 1) if t_games else None
            ctg_pv = max((len(r["player_views"]) for r in t_rows), default=0)
            ctg_lv = max((len(r["lineup_views"]) for r in t_rows), default=0)

            notable: list[str] = []
            if avg_poss is not None and abs(avg_poss - game.poss) >= 2.0:
                direction = "faster" if game.poss > avg_poss else "slower"
                notable.append(
                    f"Pace shift: L5 avg {avg_poss:.1f} vs tonight proj {game.poss:.1f} ({direction})"
                )
            for r in sorted(t_rows, key=lambda x: x["l5"]["pts_avg"], reverse=True)[:6]:
                for tr in r["l5"]["trends"]:
                    notable.append(f"{r['player']}: {tr}")
            key_outs = [
                f"{n.player} ({n.status})"
                for n in notes
                if n.status.lower() in {"out", "doubtful", "questionable", "out for season"}
            ]
            if key_outs:
                notable.append("Availability: " + ", ".join(key_outs[:4]))

            leaders = []
            if t_rows:
                top_pts = max(t_rows, key=lambda r: r["l5"]["pts_avg"])
                top_reb = max(t_rows, key=lambda r: r["l5"]["reb_avg"])
                top_ast = max(t_rows, key=lambda r: r["l5"]["ast_avg"])
                leaders = [
                    f"{top_pts['player']} {top_pts['l5']['pts_avg']:.1f} PPG",
                    f"{top_reb['player']} {top_reb['l5']['reb_avg']:.1f} RPG",
                    f"{top_ast['player']} {top_ast['l5']['ast_avg']:.1f} APG",
                ]

            r_info = ratings.get(team)
            out.append(
                {
                    "event_id": game.event_id,
                    "matchup": f"{game.away}@{game.home}",
                    "team": team,
                    "opponent": opp,
                    "l5_games": len(t_games),
                    "l5_ppg": avg_pts,
                    "l5_poss": avg_poss,
                    "proj_poss": round(game.poss, 1),
                    "ctg_player_views": ctg_pv,
                    "ctg_lineup_views": ctg_lv,
                    "net_per100": round(r_info["net_per100"], 1) if r_info else None,
                    "leaders": leaders,
                    "notable": notable,
                }
            )
    return out


def project(result, logs, profiles, *, outlier_props=None):
    samples = _samples(logs, profiles, result.day)
    priors, columns = _priors(samples)
    rows = []
    surge_histories = []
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
                for combo, parts, attrs in (
                    ("PRA", ("PTS", "REB", "AST"), ("pts", "reb", "ast")),
                    ("PR", ("PTS", "REB"), ("pts", "reb")),
                    ("PA", ("PTS", "AST"), ("pts", "ast")),
                ):
                    observed = [sum(getattr(g, a) for a in attrs) for g in history]
                    mu = sum(stats[p]["mean"] for p in parts)
                    dispersion = ((len(history) - 1) * variance(observed) + 5) / (
                        (len(history) - 1) * mean(observed) + 5
                    )
                    stats[combo] = {"mean": round(mu, 4), "variance": round(mu * dispersion, 4)}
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
                        l5=_l5_player_stats(history, stats),
                    )
                )
                surge_histories.append(history)
    return {
        "status": "shadow" if rows else "no_eligible_players",
        "rows": rows,
        "team_l5_trends": _team_l5_trends(result, logs, rows),
        "l3_surges": scan_player_surges(surge_histories, outlier_props=outlier_props),
        "ridge_features": columns,
        "log_rows": len(logs),
    }


def build_player_report(result, cache_dir, *, outlier_props=None):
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
    report = project(result, logs, profiles, outlier_props=outlier_props)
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
        "| Team | Player | Status | Games | Min | CTG | Method | PTS | REB | AST | 3PM | PRA | PR | PA |",
        "|---|---|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---:|",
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
        for market in (*MARKETS, "PRA", "PR", "PA"):
            if market in row["stats"]:
                stat = row["stats"][market]
            else:
                parts = {
                    "PRA": ("PTS", "REB", "AST"),
                    "PR": ("PTS", "REB"),
                    "PA": ("PTS", "AST"),
                }[market]
                stat = {
                    "mean": sum(row["stats"][p]["mean"] for p in parts),
                    "variance": sum(row["stats"][p]["variance"] for p in parts),
                }
            cells.append(f"{stat['mean']:.2f} / {stat['variance']:.2f}")
        lines.append("| " + " | ".join(cells) + " |")

    team_trends = report.get("team_l5_trends") or []
    if team_trends:
        lines += ["", "## Past 5 Games & CTG Assessment (Team & Player Trends)", ""]
        for t in team_trends:
            ppg_s = f"{t['l5_ppg']:.1f} PPG" if t.get("l5_ppg") is not None else "n/a PPG"
            poss_s = f"{t['l5_poss']:.1f}" if t.get("l5_poss") is not None else "n/a"
            net_s = f" | Net {t['net_per100']:+.1f}" if t.get("net_per100") is not None else ""
            lines.append(
                f"- **{t['team']} ({t['matchup']}):** Last {t['l5_games']}g avg {ppg_s}, "
                f"pace {poss_s} (tonight proj {t['proj_poss']:.1f}){net_s} · "
                f"CTG {t['ctg_player_views']}/15 player, {t['ctg_lineup_views']}/9 lineup."
            )
            if t.get("leaders"):
                lines.append("  - *L5 Leaders:* " + " · ".join(t["leaders"]))
            if t.get("notable"):
                lines.append("  - *Notable Trends:* " + "; ".join(t["notable"]))

    l5_rows = [r for r in report["rows"] if r.get("l5")]
    if l5_rows:
        # Keep top 5 rotation players per team by usage (fallback to projected minutes).
        by_team: defaultdict[str, list[dict]] = defaultdict(list)
        for r in l5_rows:
            by_team[r["team"]].append(r)
        top_rows: list[dict] = []
        for team in sorted(by_team):
            ranked = sorted(
                by_team[team],
                key=lambda r: (r.get("usage") or 0.0, r["minutes"]),
                reverse=True,
            )[:5]
            top_rows.extend(ranked)
        lines += [
            "",
            "## Top-Usage Players — Last 5 Games & Safe Alt Combo Floors",
            "",
            "| Team | Player | L5 Min | L5 PRA (Min / Avg) | L5 PR (Min / Avg) | L5 PA (Min / Avg) | Proj (PRA / PR / PA) | Safest High-Prob Alt Combo |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in top_rows:
            l5 = r["l5"]
            lines.append(
                f"| {r['team']} | {r['player']} | {l5['min_lo']:.0f}–{l5['min_hi']:.0f} | "
                f"{l5['pra_min']} / {l5['pra_avg']:.1f} | "
                f"{l5['pr_min']} / {l5['pr_avg']:.1f} | "
                f"{l5['pa_min']} / {l5['pa_avg']:.1f} | "
                f"{l5['proj_pra']:.1f} / {l5['proj_pr']:.1f} / {l5['proj_pa']:.1f} | "
                f"{l5['safest_combo']} |"
            )

    lines.extend(render_l3_surges(report.get("l3_surges") or []))

    return lines + [""]
