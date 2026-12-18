"""Markdown renderer for :class:`outlier_nba.slate_report.SlateResult` (sections A-I).

Commentary is derived from the result and nothing here is specific to one slate. The
caveats in section A are unconditional because they describe the data source and the model,
not the day; the one cited backtest figure there is a fixed reference, dated in the text.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from zoneinfo import ZoneInfo

from outlier_nba.slate_report import Candidate, GameProjection, SlateResult

ET = ZoneInfo("America/New_York")


def _pct(x: float, nd: int = 1) -> str:
    return f"{100 * x:+.{nd}f}%"


def _pp(x: float, nd: int = 1) -> str:
    return f"{100 * x:.{nd}f}%"


def _sel(c: Candidate) -> str:
    if c.market == "ML":
        return f"{c.team} ML"
    if c.market == "SPREAD":
        line = c.line if c.side == "HOME" else -(c.line or 0.0)
        return f"{c.team} {(line or 0.0) + 0.0:+g}"  # -0.0 + 0.0 is 0.0: no "-0" pick'em
    if c.market in ("HOME_TOTAL", "AWAY_TOTAL"):
        return f"{c.team} TT {c.side.title()} {c.line:g}"
    return f"{c.side.title()} {c.line:g}"


def _tip(p: GameProjection) -> str:
    return p.tip.astimezone(ET).strftime("%H:%M ET")


def _state(p: GameProjection) -> str:
    if p.status.endswith(("IN_PROGRESS", "HALFTIME", "END_PERIOD")):
        return "in progress"
    for suffix in ("FINAL", "POSTPONED", "CANCELED", "SUSPENDED", "DELAYED", "FORFEIT"):
        if p.status.endswith(suffix):
            return suffix.lower()
    return "tipped" if p.started else "pre-tip"


def _section_a(r: SlateResult, bets: list[Candidate]) -> list[str]:
    cfg, st = r.config, r.state_summary
    nz = st["noise"]
    prog = sum(_state(p) == "in progress" for p in r.projections)
    pre = [p for p in r.projections if not p.started and p.lines]
    tipped = sum(p.started for p in r.projections) - prog
    run = r.run_utc.astimezone(ET)
    return [
        f"# NBA Master Betting Pipeline V3.0 — {r.day}",
        f"*Run {run:%Y-%m-%d %H:%M ET} · {cfg.n_draws:,} simulations per game · seed {cfg.seed} "
        "· SHADOW/UNPROMOTED model*\n",
        "## A. Execution Summary\n",
        f"- **Slate:** {len(r.projections)} games on {r.day} (ET). At run time {prog} were in "
        f"progress, {tipped} more had tipped or were within {cfg.pretip_buffer_min:g} minutes of "
        f"tip, **{len(pre)} were still pre-tip** and bettable.",
        f"- **Model:** repo team model (`outlier_nba`), as-of fit on {st['games_in_store']:,} "
        f"stored games, {st['season_games_fitted']} games of {st['season']} through "
        f"{st['last_result_day']}. Params `{st['params_source']}`; fitted noise σ_margin "
        f"{nz['sigma_margin']:.1f}, σ_total {nz['sigma_total']:.1f}, σ_e {nz['sigma_e']:.1f}/100, "
        f"ρ {nz['rho']:.2f}.",
        "- **Simulation:** per game, draw possessions (log-normal) and correlated per-100 "
        "efficiencies, regulation score, overtime loop. It simulates possession *counts* and "
        "efficiency, not each possession; its variances are calibrated to realized NBA "
        "margins/totals. Spread, total and ML read the same draws.",
        f"- **Sizing:** quarter-Kelly, 1u = 1% bankroll, EV band {cfg.min_edge:.0%}–"
        f"{cfg.max_edge:.0%}; caps {cfg.cap_bet:g}u bet / {cfg.cap_game:g}u game / "
        f"{cfg.cap_day:g}u day.",
        f"- **Result:** {len(r.candidates)} outcomes priced, **{len(bets)} qualified**, "
        f"{sum(b.units for b in bets):.1f}u staked.\n",
        "**Read this first:**",
        "1. **Outlier is the primary price source.** ESPN is the fallback for a missing "
        "same-book game board. The market receipt records capture time and available book IDs. "
        "A capture time does not establish when a sportsbook last updated the quote.",
        "2. Outlier player-prop quotes are retained in the market receipt for research. This "
        "team-model report prices full-game spreads, totals and moneylines.",
        "3. **Injuries and CTG on/off adjustments.** Fresh injury impacts from CTG player on/off "
        "data are applied to team net ratings before simulation when available; F10 rejects a game "
        "only for unmodeled fresh listings of a star or key-rotation player "
        f"(priority ≤{cfg.max_blocking_priority}) or an unranked listing, falling back to ESPN's "
        "unranked listings for any team Outlier did not answer.",
        *(
            []
            if r.injuries_verified
            else [
                "   **The injury feed was empty or unavailable, so every candidate is rejected (F10).**"
            ]
        ),
        "4. **The model is unpromoted and has lost to the market out of sample** (per the "
        "repo's backtest dated 2026-10, `docs/nba/phase2-market-backtest.md`: worse log loss than "
        "the closing market, confidence interval excluding zero). Every edge is "
        f"model-only unless marked *anchored* (model at {cfg.blend_weight:.1%} weight against the "
        "devigged market, the weight the repo fitted on earlier seasons).",
        *([f"5. Not simulated: {'; '.join(r.skipped)}."] if r.skipped else []),
        "",
        f"**Gates:** F1 pre-tip (≥{cfg.pretip_buffer_min:g} min) · F2 results fresh ≤7d "
        "(enforced when the team state is built) · F3 teams resolved, venue known · "
        f"F4 −{abs(cfg.price_min)} ≤ price < +{cfg.price_max} · F5 probabilities available · "
        f"F6 EV ≥{cfg.min_edge:.0%} and quarter-Kelly ≥0.5u · F7 EV ≤{cfg.max_edge:.0%} (larger "
        f"= model error) · F8 |model − devigged market| ≤{cfg.max_gap * 100:.0f} pts · "
        f"F9 EV >0 after a {cfg.stress_pts:g}-pt adverse shift · F10 no Out/Doubtful/"
        f"Questionable listing dated ≤{cfg.fresh_injury_hours:g}h on either team for an "
        "important or unranked player, and a usable injury feed · "
        f"F11 overround 1.00–{cfg.max_overround:.2f} · F12 caps and one exposure per side per game.\n",
    ]


def _section_b(r: SlateResult) -> list[str]:
    out = [
        "## B. Complete Game Projection Board\n",
        "| Game | Tip | Status | Proj score (A–H) | Margin (H) | Total | P(home) | P(OT) "
        "| Book spread / total / ML (H/A) | Model − book |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for g in r.projections:
        ln = g.lines
        if ln:
            n_extra = len(g.all_lines) - 1
            book_label = f"{ln.book} (+{n_extra} books)" if n_extra > 0 else ln.book
            book = (f"{book_label} via {ln.source}: {ln.sp_home_line:+g} / {ln.tot_line:g}"
                    f" / {ln.ml_home}/{ln.ml_away}")
            diff = (
                f"spr {g.margin_mean + ln.sp_home_line:+.1f}, tot {g.total_mean - ln.tot_line:+.1f}"
            )
        else:
            book, diff = "no line", "—"
        out.append(
            f"| {g.away}@{g.home} | {_tip(g)} | {_state(g)} | {g.away_pts:.1f}–{g.home_pts:.1f} | "
            f"{g.margin_mean:+.1f} | {g.total_mean:.1f} (80%: {g.total_p10:.0f}–{g.total_p90:.0f}) | "
            f"{_pp(g.p_home)} | {_pp(g.p_ot)} | {book} | {diff} |"
        )
    out += [
        "\n*Model − book: spread = model home margin implied vs the book's home line (positive = "
        "model likes the home side more); total = model total minus book total.*\n",
        "**Matchup efficiency (as-of ratings, points per 100 possessions vs league average):**\n",
        "| Team | Off | Def (pos = good) | Net | Elo |",
        "|---|---|---|---|---|",
    ]
    for team, row in sorted(r.ratings.items(), key=lambda kv: -kv[1]["net_per100"]):
        out.append(
            f"| {team} | {row['off_per100']:+.1f} | {row['def_per100']:+.1f} | "
            f"{row['net_per100']:+.1f} | {row['elo']:.0f} |"
        )
    return [*out, ""]


def _format_game_injuries(g: GameProjection) -> str:
    """Compact injury summary for a game's Over/Under ranking row."""
    parts = [f"{g.away}: " + ", ".join(f"{n.player} ({n.status})" for n in g.injuries_away)] if g.injuries_away else []
    if g.injuries_home:
        parts.append(f"{g.home}: " + ", ".join(f"{n.player} ({n.status})" for n in g.injuries_home))
    return "; ".join(parts) or "none listed"


def _section_b_totals(r: SlateResult) -> list[str]:
    """Rank pre-tip games most likely to go OVER and most likely to go UNDER."""
    priced = [g for g in r.projections if g.lines is not None and not g.started]
    if not priced:
        return []
    tot_cands: dict[tuple[str, str], Candidate] = {
        (c.event_id, c.side): c for c in r.candidates if c.market == "TOTAL"
    }

    def _side_rows(side: str) -> list[str]:
        def _sort_key(g: GameProjection) -> tuple[float, float]:
            ln = g.lines
            assert ln is not None  # `priced` only keeps projections with lines
            c = tot_cands.get((g.event_id, side))
            prob = c.p_model if c is not None else 0.5
            diff = (g.total_mean - ln.tot_line) if side == "OVER" else (ln.tot_line - g.total_mean)
            return (prob, diff)

        rows = [
            f"| Game | Tip | Line (Book) | Model Total | Diff | P({side.title()}) | EV | Anchored | Injuries |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for g in sorted(priced, key=_sort_key, reverse=True):
            ln = g.lines
            assert ln is not None
            c = tot_cands.get((g.event_id, side))
            odds = ln.tot_over_odds if side == "OVER" else ln.tot_under_odds
            prob_s = _pp(c.p_model) if c is not None else "—"
            ev_s = _pct(c.edge) if c is not None else "—"
            anc_s = _pct(c.edge_blend) if c is not None else "—"
            diff = g.total_mean - ln.tot_line
            rows.append(
                f"| {g.away}@{g.home} | {_tip(g)} | {ln.tot_line:g} ({ln.book} {odds:+d}) | "
                f"{g.total_mean:.1f} (pace {g.poss:.1f}) | {diff:+.1f} | {prob_s} | {ev_s} | {anc_s} | "
                f"{_format_game_injuries(g)} |"
            )
        return rows

    return [
        "### Best Games Most Likely to Go OVER\n",
        *_side_rows("OVER"),
        "",
        "### Best Games Most Likely to Go UNDER\n",
        *_side_rows("UNDER"),
        "",
    ]


def _section_c(r: SlateResult) -> list[str]:
    out = [
        "## C. Master Value Board (all priced outcomes, sorted by model EV)\n",
        "EV = model-only expected profit per unit, push-aware. **Stress** = EV after the adverse "
        "shift. **Anchored** = EV with the model blended into the devigged market. Games that "
        "had already tipped are priced for reference only.\n",
        "| Game | Bet | Odds | Model p | Mkt p | EV | Stress | Anchored | Qtr-Kelly | Gates |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in sorted(r.candidates, key=lambda c: -c.edge):
        out.append(
            f"| {c.game} | {_sel(c)} | {c.odds:+d} | {_pp(c.p_model)} | {_pp(c.p_market)} | "
            f"{_pct(c.edge)} | {_pct(c.edge_stress)} | {_pct(c.edge_blend)} | "
            f"{c.kelly_units:.1f}u | {c.codes} |"
        )
    return [*out, ""]


def _section_d(r: SlateResult, bets: list[Candidate]) -> list[str]:
    games = {p.event_id: p for p in r.projections}
    out = ["## D. Top Bet Analysis\n"]
    for b in bets:
        g = games[b.event_id]
        inj = [*g.injuries_home, *g.injuries_away]
        out += [
            f"### {b.game} — {_sel(b)} ({b.odds:+d}), {b.units:.1f}u\n",
            f"- **Model:** {g.away} {g.away_pts:.1f} – {g.home} {g.home_pts:.1f}; {g.home} "
            f"projected {g.margin_mean:+.1f} (σ {g.margin_sd:.1f}). Win {_pp(b.p_win)}, push "
            f"{_pp(b.p_push)}, fair price {b.fair_odds} vs book {b.odds:+d}.",
            f"- **Edge:** EV {_pct(b.edge)} model-only; {_pct(b.edge_stress)} under the adverse "
            f"shift; **{_pct(b.edge_blend)} market-anchored**. Model–market gap "
            f"{100 * (b.p_model - b.p_market):+.1f} pts.",
        ]
        if b.breakeven is not None:
            out.append(
                f"- **Kill line:** still +EV at this price down to a line of **{b.breakeven:+g}** "
                f"({'home handicap' if b.market == 'SPREAD' else 'total'}); worse than that, pass. "
                f"Pass too if the price is worse than the model-fair {b.fair_odds}."
            )
        out += [
            "- **Injuries listed:** "
            + (
                "; ".join(f"{n.player} ({n.status})" for n in inj)
                or ("none listed" if r.injuries_verified else "injury feed unavailable")
            )
            + ".",
            "- **Risks:** team-level model with CTG on/off injury deltas (no lineup/rest inputs); "
            + (
                "multi-book Outlier capture (quote-update time unknown)"
                if any(len(p.all_lines) > 1 for p in r.projections)
                else "single-book quote-update time unknown"
            )
            + "; the model has underperformed the closing market out of sample"
            + (
                "; the market-anchored EV is not positive, so the edge may be model noise."
                if b.edge_blend <= 0
                else "."
            ),
            "",
        ]
    if not bets:
        out.append("No outcome cleared every gate.\n")
    near = sorted(
        (c for c in r.candidates if c.units == 0 and c.edge >= r.config.min_edge
         and not any(f.startswith("F1 ") for f in c.fails)),
        key=lambda c: -c.edge,
    )[:4]  # fmt: skip
    big = [c for c in r.candidates if any(f.startswith(("F7 ", "F8 ")) for f in c.fails)]
    if near:
        out.append("**Largest rejected edges:**\n")
        for c in near:
            g = games[c.event_id]
            out.append(
                f"- **{c.game} {_sel(c)} ({c.odds:+d}):** model EV {_pct(c.edge)}, gates "
                f"{c.codes}. Model total {g.total_mean:.1f} / margin {g.margin_mean:+.1f}"
                + (
                    f" vs book {g.lines.tot_line:g} / {g.lines.sp_home_line:+g}."
                    if g.lines
                    else "."
                )
            )
        if big:
            out.append(
                f"\n{len(big)} outcome(s) failed F7/F8 (an implausibly large edge or a wide "
                "model-market gap). A gap like that against a sharper price usually means the "
                "model cannot see something the market prices (tonight's availability, rest, "
                "rotations), not that the market is wrong.\n"
            )
        else:
            out.append("")
    return out


def _section_e(r: SlateResult) -> list[str]:
    out = [
        "## E. Best Opportunity by NBA Market\n",
        "| Market | Best model-EV outcome (pre-tip) | EV | Anchored | Gates | Verdict |",
        "|---|---|---|---|---|---|",
    ]
    pre = [c for c in r.candidates if not any(f.startswith("F1 ") for f in c.fails)]
    for mks, label in (
        (("ML",), "Moneyline"),
        (("SPREAD",), "Spread"),
        (("TOTAL",), "Game total"),
        (("HOME_TOTAL", "AWAY_TOTAL"), "Team totals"),
    ):
        best = sorted((c for c in pre if c.market in mks), key=lambda c: -c.edge)
        if best:
            c = best[0]
            out.append(
                f"| {label} | {c.game} {_sel(c)} ({c.odds:+d}) | {_pct(c.edge)} | "
                f"{_pct(c.edge_blend)} | {c.codes} | {'qualified' if c.units > 0 else 'rejected'} |"
            )
        else:
            out.append(f"| {label} | no pre-tip line | — | — | — | no data |")
    out += [
        "| Player props / alt ladders | research only | — | — | — | unpriced |\n",
    ]
    return out


def _section_f(r: SlateResult, bets: list[Candidate]) -> list[str]:
    reasons: Counter[str] = Counter()
    for c in r.candidates:
        if c.units == 0:
            reasons.update(c.fails)
    out = [
        "## F. Rejected Opportunity Board\n",
        f"{len(r.candidates) - len(bets)} of {len(r.candidates)} outcomes rejected. Failure "
        "counts (an outcome can fail several):\n",
        "| Gate | Outcomes failing |",
        "|---|---|",
    ]
    out += [f"| {f} | {n} |" for f, n in sorted(reasons.items(), key=lambda kv: -kv[1])]
    return [*out, "\nFull per-outcome gate codes are in Section C.\n"]


def _bet_card_rationale(r: SlateResult, b: Candidate, g: GameProjection) -> list[str]:
    """Explain why a qualified Bet Card pick makes sense under current matchup circumstances."""
    away_r = r.ratings.get(g.away, {})
    home_r = r.ratings.get(g.home, {})
    has_ratings = bool(away_r and home_r)
    rating_note = (
        f" Ratings context: {g.away} (Off {away_r['off_per100']:+.1f}, Def {away_r['def_per100']:+.1f}, "
        f"Net {away_r['net_per100']:+.1f}, Elo {away_r['elo']:.0f}) vs {g.home} "
        f"(Off {home_r['off_per100']:+.1f}, Def {home_r['def_per100']:+.1f}, "
        f"Net {home_r['net_per100']:+.1f}, Elo {home_r['elo']:.0f}) across ~{g.poss:.1f} projected possessions."
        if has_ratings
        else f" Projected pace: ~{g.poss:.1f} possessions."
    )

    if b.market in ("HOME_TOTAL", "AWAY_TOTAL"):
        proj_team_pts = g.home_pts if b.team == g.home else g.away_pts
        opp = g.away if b.team == g.home else g.home
        line_val = b.line if b.line is not None else 0.0
        gap_pts = proj_team_pts - line_val
        opp_def_note = ""
        opp_r = r.ratings.get(opp, {})
        team_r = r.ratings.get(b.team, {})
        if opp_r and team_r:
            opp_def_note = (
                f" ({b.team} Off {team_r['off_per100']:+.1f} vs {opp} Def {opp_r['def_per100']:+.1f})"
            )
        thesis = (
            f"Model projects {b.team} at {proj_team_pts:.1f} pts ({gap_pts:+.1f} pts vs the {line_val:g} "
            f"line{opp_def_note}), supporting the {b.side} at {_pp(b.p_win)} win probability "
            f"(fair {b.fair_odds} vs posted {b.odds:+d})."
        )
    elif b.market == "TOTAL":
        line_val = b.line if b.line is not None else 0.0
        gap_pts = g.total_mean - line_val
        thesis = (
            f"Combined projection is {g.total_mean:.1f} pts (80% range {g.total_p10:.0f}–{g.total_p90:.0f}, "
            f"{gap_pts:+.1f} pts vs {line_val:g}), giving {b.side} {_pp(b.p_win)} win probability "
            f"(fair {b.fair_odds} vs posted {b.odds:+d})."
        )
    elif b.market == "SPREAD":
        line_val = b.line if b.line is not None else 0.0
        spr_edge = g.margin_mean + line_val
        thesis = (
            f"Model projects {g.home} margin at {g.margin_mean:+.1f} ({spr_edge:+.1f} pts vs home line "
            f"{line_val:+g}), backing {b.team} at {_pp(b.p_model)} non-push cover probability "
            f"(fair {b.fair_odds} vs posted {b.odds:+d})."
        )
    else:  # ML
        thesis = (
            f"Model gives {b.team} {_pp(b.p_model)} win probability (projected {g.away} {g.away_pts:.1f} – "
            f"{g.home} {g.home_pts:.1f}; OT {_pp(g.p_ot)}) vs market-implied {_pp(b.p_market)}, "
            f"making {b.odds:+d} value against fair {b.fair_odds}."
        )

    inj = [*g.injuries_home, *g.injuries_away]
    inj_note = (
        "; ".join(f"{n.player} ({n.status})" for n in inj)
        if inj
        else ("none listed" if r.injuries_verified else "injury feed unavailable")
    )
    anchor_note = (
        "Confirmed positive when market-anchored"
        if b.edge_blend > 0
        else f"Model-only edge ({_pct(b.edge)} raw, {_pct(b.edge_stress)} stressed); turns {_pct(b.edge_blend)} when market-anchored, so treat as a shadow lean"
    )
    kill_note = (
        f" Kill line: {b.breakeven:+g}; pass worse than {b.fair_odds}."
        if b.breakeven is not None
        else f" Pass if price moves worse than {b.fair_odds}."
    )
    return [
        f"- **{b.game} — {_sel(b)} ({b.odds:+d}, {b.units:.1f}u):** {thesis}{rating_note} "
        f"Injuries: {inj_note}. {anchor_note}.{kill_note}"
    ]


def _section_g(r: SlateResult, bets: list[Candidate]) -> list[str]:
    games = {p.event_id: p for p in r.projections}
    out = ["## G. Official NBA Daily Bet Card\n"]
    if not bets:
        return [*out, "**No plays.**\n"]
    multi = any(len(p.all_lines) > 1 for p in r.projections)
    odds_hdr = "Odds (best of captured books)" if multi else "Odds (captured single book)"
    out += [
        f"| Bet | {odds_hdr} | Units | Model EV | Anchored EV | Status |",
        "|---|---|---|---|---|---|",
    ]
    for b in bets:
        status = "model-qualified, **low confidence**" if b.edge_blend <= 0 else "qualified"
        odds_cell = f"{b.odds:+d} ({b.book})" if b.book else f"{b.odds:+d}"
        out.append(
            f"| {b.game} **{_sel(b)}** | {odds_cell} | {b.units:.1f}u | {_pct(b.edge)} | "
            f"{_pct(b.edge_blend)} | {status} |"
        )
    out.append("\n### Why These Picks Make Sense (Circumstantial Analysis)\n")
    for b in bets:
        out.extend(_bet_card_rationale(r, b, games[b.event_id]))
    weak = [b for b in bets if b.edge_blend <= 0]
    if weak:
        out.append(
            "\n**My read:** "
            + ("these qualify" if len(weak) > 1 else "this qualifies")
            + " only on the model's own numbers. Once the model is shrunk toward the market the "
            "way the repo's backtest says to, the expected value is not positive. Treat "
            + ("them as shadow leans" if len(weak) > 1 else "it as a shadow lean")
            + ", not recommended wagers."
        )
    soonest = min((games[b.event_id] for b in bets), key=lambda g: g.tip)
    out.append(f"Re-verify each line and price first (the earliest tips {_tip(soonest)}).\n")
    return out


def _section_h(r: SlateResult, bets: list[Candidate]) -> list[str]:
    p, cfg = r.portfolio, r.config
    out = ["## H. Daily Portfolio Analysis\n"]
    if not bets or p.p_profit is None or p.worst is None or p.p50 is None:
        return [*out, "No exposure.\n"]
    per_game: defaultdict[str, float] = defaultdict(float)
    for b in bets:
        per_game[b.game] += b.units
    out += [
        f"- Exposure: {p.units:.1f}u of the {cfg.cap_day:g}u daily cap across {len(per_game)} "
        f"game(s): "
        + ", ".join(f"{g} {u:.1f}u" for g, u in per_game.items())
        + f" (game cap {cfg.cap_game:g}u).",
        f"- Model-only expected profit: **{p.ev_units:+.2f}u**. Market-anchored: "
        f"**{p.ev_units_blend:+.2f}u**.",
        f"- Simulated outcome of the card: P(profit) {_pp(p.p_profit)}, worst "
        f"{p.worst:+.1f}u, median {p.p50:+.2f}u.",
        "- Correlation: games are independent in the simulation; ML and spread on the same side "
        "count as one exposure, and a total is separate.\n",
    ]
    return out


def _section_i(r: SlateResult, bets: list[Candidate]) -> list[str]:
    out = ["## I. Final NBA Slate Verdict\n"]
    if not bets:
        return [*out, "**PASS.** Nothing cleared the gates.\n"]
    weak = [b for b in bets if b.edge_blend <= 0]
    blind = any(f.startswith(("F7 ", "F8 ")) for c in r.candidates for f in c.fails)
    names = ", ".join(f"{b.game} {_sel(b)} ({b.units:.1f}u)" for b in bets)
    multi = any(len(p.all_lines) > 1 for p in r.projections)
    if len(weak) == len(bets):
        lines_note = "multi-book Outlier lines" if multi else "single-book"
        missing_note = "" if multi else "multi-book odds, "
        out.append(
            f"**Lean PASS.** {len(bets)} play(s) cleared the model's gates ({names}), but none "
            f"is confirmed once the model is anchored to the market, and the lines are {lines_note}."
            + (
                " Large model edges elsewhere were rejected as likely missing-information "
                "artifacts."
                if blind
                else ""
            )
            + f" For a real card: {missing_note}props, and a lineup/rest layer."
        )
    else:
        src_note = "Multi-book Outlier prices" if multi else "Single-book research prices"
        out.append(
            f"**{len(bets)} play(s) qualified** ({names}); {len(bets) - len(weak)} keep a "
            f"positive expected value after market anchoring. {src_note} and "
            "prices from an unpromoted model: size down and re-verify before betting."
        )
    return [*out, ""]


def _injury_alert_banner(r: SlateResult) -> list[str]:
    alerts = [
        a for a in (getattr(r, "injury_alerts", ()) or ()) if a.get("recommendation")
    ]
    if not alerts:
        return []
    out = ["## HIGH-PRIORITY INJURY & UNDER ESCALATION\n"]
    for a in alerts:
        team = a.get("team", "")
        player = a.get("player", "")
        prev_s = a.get("prev_status", "")
        new_s = a.get("new_status", "")
        reason = a.get("reason", "")
        rec = a.get("recommendation", "")
        parts = [f"**{team} · {player}** ({prev_s} -> {new_s})"]
        if reason:
            parts.append(str(reason))
        if rec:
            parts.append(f"**{rec}**")
        out.append("- " + " — ".join(parts))
    return [*out, ""]


def _section_top_prop_overs(r: SlateResult) -> list[str]:
    """Render top player prop OVERs (PRA, PTS, REB, AST) from recent form + matchup."""
    props = getattr(r, "top_prop_overs", ()) or ()
    if not props:
        return []
    out = [
        "## Top Player Prop Overs (Recent Form + Matchup)\n",
        "Active players only (`Out`, `Doubtful`, and `Questionable` excluded). "
        "Ranked by L10/L5/Season hit rates, average margin over the line, and Hashtag DvP.\n",
        "| Market | Player | Matchup | Line (Book) | L5 | L10 | Season | DvP / Context |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for p in props:
        starter_mark = "*" if p.get("starter") else ""
        pos = p.get("pos") or "—"
        dvp = p.get("dvp") or "—"
        out.append(
            f"| **{p['market']}** | {p['player']} ({p['team']}, {pos}{starter_mark}) | "
            f"{p['matchup']} | Over {p['line']:g} ({p['odds']:+d} {p['book']}) | "
            f"{100 * p['l5_hit']:.0f}% ({p['l5_avg']:.1f}) | "
            f"{100 * p['l10_hit']:.0f}% ({p['l10_avg']:.1f}) | "
            f"{100 * p['szn_hit']:.0f}% ({p['szn_avg']:.1f}, {p['n_games']}g) | {dvp} |"
        )
    return [*out, "\n*\\* = projected starter in daily lineup feed.*\n"]


def _format_performer(p: dict) -> str:
    star = "*" if p.get("starter") else ""
    pos = f"{p['pos']}{star}" if p.get("pos") else ("starter" if p.get("starter") else "rot")
    return (
        f"{p['player']} ({pos}, {p['min_l5']:.1f}m): "
        f"{p['pts_l5']:.1f}p / {p['reb_l5']:.1f}r / {p['ast_l5']:.1f}a (PRA {p['pra_l5']:.1f})"
    )


def _section_game_scripts(r: SlateResult) -> list[str]:
    """Render per-matchup game scripts and top performers for every game on the slate."""
    if not r.projections:
        return []
    scripts = getattr(r, "game_scripts", ()) or ()
    by_eid = {s["event_id"]: s for s in scripts if "event_id" in s}
    out = ["## Matchup Game Scripts & Top Performers\n"]
    for g in r.projections:
        s = by_eid.get(g.event_id)
        if s is not None:
            out.append(f"### {s['game']} ({_tip(g)}, {_state(g)})\n")
            out.append(f"- **Game Script:** {s['narrative']}")
            out.append(f"- **Injuries:** {s['injuries']}")
            away_tp = ", ".join(_format_performer(p) for p in s.get("away_top_performers") or ()) or "unavailable"
            home_tp = ", ".join(_format_performer(p) for p in s.get("home_top_performers") or ()) or "unavailable"
            out.append(f"- **{g.away} Top Performers (L5):** {away_tp}")
            out.append(f"- **{g.home} Top Performers (L5):** {home_tp}\n")
        else:
            fav = g.home if g.margin_mean >= 0 else g.away
            book_note = (
                f"Book {g.lines.book}: {g.home} {g.lines.sp_home_line:+g}, O/U {g.lines.tot_line:g}"
                if g.lines
                else "No book line"
            )
            out.append(f"### {g.away}@{g.home} ({_tip(g)}, {_state(g)})\n")
            out.append(
                f"- **Game Script:** Model projects {g.away} {g.away_pts:.1f} – {g.home} {g.home_pts:.1f} "
                f"({fav} by {abs(g.margin_mean):.1f}, total {g.total_mean:.1f}, pace {g.poss:.1f} poss). {book_note}."
            )
            out.append(f"- **Injuries:** {_format_game_injuries(g)}\n")
    return out


def render_markdown(r: SlateResult) -> str:
    bets = [c for c in r.candidates if c.units > 0]
    lines: list[str] = []
    for part in (
        _section_a(r, bets), _injury_alert_banner(r), _section_b(r), _section_b_totals(r),
        _section_c(r), _section_d(r, bets), _section_e(r), _section_f(r, bets),
        _section_g(r, bets), _section_h(r, bets), _section_i(r, bets),
        _section_game_scripts(r), _section_top_prop_overs(r),
    ):  # fmt: skip
        lines += part
    from outlier_nba.player_model import render_players
    from outlier_nba.player_props import render_prop_board

    lines.extend(render_players(r.player_report))
    if isinstance(r.player_report, dict):
        lines.extend(render_prop_board(r.player_report.get("prop_board")))
    return "\n".join(lines) + "\n"


__all__ = ["render_markdown"]
