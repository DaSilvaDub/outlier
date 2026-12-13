"""Standardized NFL Master Daily Slate Report & Individual Matchup Master Reports.

Enforces the cross-sport deliverable standard for NFL:
- Master Daily Slate Report: reports/<YYYY-MM-DD>_master_daily_report.md
  (and reports/NFL/<YYYY-MM-DD>_master_daily_report.md)
- Individual Matchup Master Reports: reports/<YYYY-MM-DD>_<AWAY>_at_<HOME>_master.md
  (and reports/NFL/<YYYY-MM-DD>_<AWAY>_at_<HOME>_master.md)
- Desktop Export: C:\\Users\\dasil\\OneDrive\\Desktop\\Today\\Fresh_Data\\NFL\\04_Reports\\
- Google Drive Export: G:\\My Drive\\today\\Fresh_Data\\NFL\\04_Reports\\
- Audit Ledger Registration: analysis_audit_log.jsonl (for nightly postgame audit)
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from outlier_nfl.constants import resolve_reports_dir
from outlier_nfl.utils import safe_read_json

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import analysis_audit_logger as audit_logger  # noqa: E402


def _unwrap_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("records"), list):
        return [r for r in payload["records"] if isinstance(r, dict)]
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    return []


def _team_total_lean(projected: float, line: Any, game_total: float) -> str:
    """OVER/UNDER for a team total: the projection against that team's own line."""
    try:
        return "OVER" if projected > float(line) else "UNDER"
    except (TypeError, ValueError):
        return "OVER" if projected > game_total / 2 else "UNDER"


def _format_odds(odds: Any) -> str:
    try:
        val = int(float(odds))
        return f"+{val}" if val > 0 else str(val)
    except (TypeError, ValueError):
        return str(odds or "-")


def render_nfl_matchup_master_markdown(
    *,
    slate_date: str,
    script: Mapping[str, Any],
    env: Mapping[str, Any] | None = None,
    matchup_picks: Sequence[Mapping[str, Any]] = (),
    calibrated_props: Sequence[Mapping[str, Any]] = (),
    weather: Mapping[str, Any] | None = None,
) -> str:
    """Render a comprehensive NFL Individual Matchup Master Report (<DATE>_<AWAY>_at_<HOME>_master.md)."""
    env = env or {}
    home = str(script.get("home_team") or env.get("home_team") or "HOME").strip().upper()
    away = str(script.get("away_team") or env.get("away_team") or "AWAY").strip().upper()
    matchup = str(script.get("matchup") or env.get("matchup") or f"{away} @ {home}")
    script_type = str(script.get("script_type") or "COMPETITIVE")
    home_score = float(script.get("home_score") or 21.0)
    away_score = float(script.get("away_score") or 21.0)
    # 0.0 is a pick'em, not a missing spread. Only None falls through.
    raw_spread = script.get("home_spread")
    if raw_spread is None:
        raw_spread = env.get("primary_spread_line")
    home_spread = float(raw_spread if raw_spread is not None else 0.0)
    total = float(script.get("total") or env.get("primary_total_line") or 44.0)
    spread_lean = str(script.get("spread_lean") or "HOME")
    total_lean = str(script.get("total_lean") or "UNDER")

    if spread_lean == "AWAY":
        backed_spread = f"{away} {-home_spread:+.1f}"
    else:
        backed_spread = f"{home} {home_spread:+.1f}"

    src_bits: list[str] = []
    if script.get("total_source") == "default":
        src_bits.append("total=default")
    if script.get("home_tt_source") == "default" or script.get("away_tt_source") == "default":
        src_bits.append("team_totals=default")
    src_note = f" ⚠️ PLACEHOLDER ({', '.join(src_bits)})" if src_bits else ""

    # A team total splits the game total by the spread, so the favourite gets the larger half.
    # ``home_spread`` is the home team's handicap and is negative when home is favoured, hence
    # home = (total - home_spread) / 2. A line quoted by the games feed always wins.
    away_tt_line = env.get("away_team_total_line") or round((total + home_spread) / 2, 1)
    home_tt_line = env.get("home_team_total_line") or round((total - home_spread) / 2, 1)

    validated_picks = [p for p in matchup_picks if p.get("verdict") == "VALIDATED"]
    provisional_picks = [p for p in matchup_picks if p.get("verdict") == "PROVISIONAL"]

    lines: list[str] = [
        f"# NFL MATCHUP MASTER REPORT: {away} @ {home}",
        f"**Slate Date:** {slate_date} | **Matchup:** `{matchup}` | **Event ID:** `{script.get('event_id') or env.get('event_id') or 'N/A'}`",
        f"**Generated (UTC):** `{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}` | **Engine:** Outlier Deterministic 6-Pillar NFL Pipeline (Paid Reasoning: OFF)",
        "",
        "---",
        "",
        "## 1. Executive Game Script & Model Projection",
        "",
        f"- **Primary Script Classification:** `{script_type}`",
        f"- **Projected Score:** **{away} {away_score:.1f} – {home} {home_score:.1f}** (Projected Total: **{away_score + home_score:.1f}**){src_note}",
        f"- **Point Spread Lean:** **{spread_lean} ({backed_spread})**",
        f"- **Game Total Lean:** **{total_lean} {total:.1f}**",
    ]

    mismatches = script.get("mismatches") or []
    if mismatches:
        lines.append("- **Verified Tape & Unit Mismatches:**")
        for item in mismatches:
            lines.append(f"  - {item}")
    else:
        lines.append(
            "- **Verified Tape & Unit Mismatches:** Neutral unit grades; priced on market consensus & usage baseline."
        )

    notes = script.get("notes") or []
    if notes:
        lines.append("- **Environment & Calibration Notes:**")
        for n in notes:
            lines.append(f"  - {n}")
    elif weather:
        lines.append(
            f"- **Weather / Venue Context:** `{weather.get('venue', 'standard')}` (Wind: {weather.get('wind_mph', 'N/A')} mph)"
        )

    lines.extend(
        [
            "",
            "## 2. Consensus Market Baseline",
            "",
            "| Market | Consensus Line | Model Projection | Model Lean | Source Integrity |",
            "| :--- | :---: | :---: | :---: | :---: |",
            f"| **Point Spread** | {home} {home_spread:+.1f} / {away} {-home_spread:+.1f} | {home} {(away_score - home_score):+.1f} | **{backed_spread}** | `{script.get('spread_source', 'market')}` |",
            f"| **Full-Game Total** | {total:.1f} | {away_score + home_score:.1f} | **{total_lean} {total:.1f}** | `{script.get('total_source', 'market')}` |",
            f"| **{away} Team Total** | {away_tt_line} | {away_score:.1f} | **{_team_total_lean(away_score, away_tt_line, total)}** | `{script.get('away_tt_source', 'market')}` |",
            f"| **{home} Team Total** | {home_tt_line} | {home_score:.1f} | **{_team_total_lean(home_score, home_tt_line, total)}** | `{script.get('home_tt_source', 'market')}` |",
            "",
            "## 3. Six-Pillar Traced Player Prop Card (Matchup Filtered)",
            "",
        ]
    )

    if validated_picks:
        lines.append("### Validated Official Matchup Plays (All 6 Pillars Verified)")
        lines.append("")
        lines.append(
            "| # | Player | Team | Market | Selection | Best Odds (Book) | Base P | Final P | Fair P | Edge | EV/u | Stake |"
        )
        lines.append(
            "| :---: | :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"
        )
        for idx, pick in enumerate(validated_picks, start=1):
            lines.append(
                f"| {idx} | **{pick.get('player_name')}** | {pick.get('team')} | `{pick.get('market')}` | "
                f"**{pick.get('position')} {pick.get('line')}** | {_format_odds(pick.get('best_odds'))} ({pick.get('best_book')}) | "
                f"{float(pick.get('base_p') or 0) * 100:.1f}% | **{float(pick.get('final_p') or 0) * 100:.1f}%** | "
                f"{float(pick.get('fair_p') or 0) * 100:.1f}% | +{float(pick.get('edge') or 0) * 100:.1f}% | "
                f"{float(pick.get('ev_per_unit') or 0):+.3f} | **{float(pick.get('stake_fraction') or 0) * 100:.1f}%** |"
            )
        lines.append("")
    else:
        lines.append("_No VALIDATED 6-pillar official stakes on this matchup at current snapshot._")
        lines.append("")

    if provisional_picks:
        lines.append("### Top Provisional Matchup Candidates (Unstaked / Gap Monitored)")
        lines.append("")
        lines.append(
            "| # | Player | Team | Market | Selection | Best Odds (Book) | Final P | Fair P | Edge | EV/u | Pillar Gaps |"
        )
        lines.append(
            "| :---: | :--- | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |"
        )
        for idx, pick in enumerate(provisional_picks[:12], start=1):
            gaps = ", ".join(str(g) for g in (pick.get("gaps") or [])) or "-"
            lines.append(
                f"| {idx} | {pick.get('player_name')} | {pick.get('team')} | `{pick.get('market')}` | "
                f"{pick.get('position')} {pick.get('line')} | {_format_odds(pick.get('best_odds'))} ({pick.get('best_book')}) | "
                f"{float(pick.get('final_p') or 0) * 100:.1f}% | {float(pick.get('fair_p') or 0) * 100:.1f}% | "
                f"+{float(pick.get('edge') or 0) * 100:.1f}% | {float(pick.get('ev_per_unit') or 0):+.3f} | `{gaps}` |"
            )
        lines.append("")

    lines.extend(["## 4. Prior-Week Tape & Efficiency Regression Signals", ""])
    prop_signals = script.get("prop_signals") or []
    if prop_signals:
        lines.append(
            "| Player / Unit | Team | Market | Side | Confidence | Signal Tag | Analytical Rationale |"
        )
        lines.append("| :--- | :---: | :--- | :---: | :---: | :--- | :--- |")
        for sig in prop_signals:
            player = sig.get("player_name") or sig.get("team") or "-"
            lines.append(
                f"| **{player}** | {sig.get('team') or '-'} | `{sig.get('market')}` | **{sig.get('side')}** | "
                f"{sig.get('confidence')} | `{sig.get('tag')}` | {sig.get('reason')} |"
            )
    else:
        lines.append(
            "_No extreme prior-week tape or efficiency-regression signals triggered for this game._"
        )

    tagged_props = [
        p
        for p in calibrated_props
        if any(
            str(tag).startswith(
                ("MATCHUP_", "HIGH_HIT_RATE_ANCHOR", "CONSISTENT_HIT_RATE", "EFFICIENCY_")
            )
            for tag in (p.get("calibration_tags") or [])
        )
    ]
    if tagged_props:
        lines.extend(["", "## 5. Calibrated Props & Alternate Floor Anchors", ""])
        lines.append(
            "| Player | Team | Market | Line | Side | Odds (Book) | Model / Hit P | Calibration Tags |"
        )
        lines.append("| :--- | :---: | :--- | :---: | :---: | :---: | :---: | :--- |")
        seen_keys: set[tuple[Any, ...]] = set()
        shown = 0
        for prop in tagged_props:
            k = (
                prop.get("player_name"),
                prop.get("market"),
                prop.get("position"),
                prop.get("line"),
            )
            if k in seen_keys:
                continue
            seen_keys.add(k)
            tags_str = ", ".join(str(t) for t in (prop.get("calibration_tags") or []))
            mp = prop.get("model_p") or prop.get("hit_rate_l10") or prop.get("hit_rate_season")
            mp_txt = f"{float(mp) * 100:.1f}%" if mp is not None else "-"
            lines.append(
                f"| {prop.get('player_name')} | {prop.get('team') or '-'} | `{prop.get('market')}` | "
                f"{prop.get('line')} | {prop.get('position')} | {_format_odds(prop.get('odds'))} ({prop.get('bookmaker') or '-'}) | "
                f"{mp_txt} | `{tags_str}` |"
            )
            shown += 1
            if shown >= 25:
                break

    if spread_lean == "AWAY":
        fav, dog = away, home
        fav_score, dog_score = away_score, home_score
    else:
        fav, dog = home, away
        fav_score, dog_score = home_score, away_score

    lines.extend(
        [
            "",
            "## 6. Three Canonical Game Script Scenarios",
            "",
            f"### Scenario 1: Front-Runner Grind ({'BASE' if script_type == 'FRONT_RUNNER_GRIND' else 'ALT'})",
            f"- {fav} controls game flow and time of possession via the ground attack. Projected {fav} {fav_score:.0f}, {dog} {dog_score:.0f}.",
            f"- Correlated expressions: {fav} spread ({backed_spread}), UNDER {total:.1f}, {fav} RB rushing attempts/yards OVER.",
            "",
            f"### Scenario 2: Competitive One-Score Window ({'BASE' if script_type == 'COMPETITIVE' else 'ALT'})",
            f"- Neutral-script back-and-forth within one possession into Q4. {dog} stays on schedule; total leans {total_lean} {total:.1f}.",
            "- Correlated expressions: Primary target-share WR/TE receptions and two-sided efficiency regression unders.",
            "",
            f"### Scenario 3: High-Tempo Shootout / Underdog Script Flip ({'BASE' if script_type == 'SHOOTOUT' else 'ALT'})",
            f"- Elevated early-down pass rate and explosive completions push combined scoring past {total:.1f}.",
            f"- Correlated expressions: OVER {total:.1f}, QB passing yards OVER, and trailing WR target volume.",
            "",
        ]
    )
    return "\n".join(lines)


def render_nfl_master_daily_report(
    *,
    slate_date: str,
    scripts: Sequence[Mapping[str, Any]],
    best_bets_payload: Mapping[str, Any] | None,
    matchup_filenames: Sequence[str],
    summary_payload: Mapping[str, Any] | None = None,
) -> str:
    """Render the NFL Master Daily Slate Report (reports/<DATE>_master_daily_report.md)."""
    best_bets_payload = best_bets_payload or {}
    counts = best_bets_payload.get("counts") or {}
    picks = best_bets_payload.get("picks") or []
    validated = [p for p in picks if isinstance(p, dict) and p.get("verdict") == "VALIDATED"]
    provisional = [p for p in picks if isinstance(p, dict) and p.get("verdict") == "PROVISIONAL"]

    lines: list[str] = [
        f"# NFL MASTER DAILY SLATE REPORT — {slate_date}",
        f"**Slate Date (US Eastern):** `{slate_date}` | **Matchups Modeled:** `{len(scripts)}` | **Candidates Evaluated:** `{best_bets_payload.get('candidates', 0)}`",
        f"**6-Pillar Verdict Breakdown:** `{counts.get('VALIDATED', len(validated))} VALIDATED` | `{counts.get('PROVISIONAL', len(provisional))} PROVISIONAL` | `{counts.get('REJECTED', 0)} REJECTED`",
        f"**Generated (UTC):** `{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}` | **Run ID:** `{(summary_payload or {}).get('run_id') or best_bets_payload.get('updated_at') or slate_date}`",
        "",
        "---",
        "",
        "## 1. Slate Matchup Projections & Master Report Index",
        "",
    ]

    if scripts:
        lines.append(
            "| Matchup (Away @ Home) | Script Classification | Projected Score | Spread Lean | Total Lean | Key Mismatch / Note | Matchup Master Report |"
        )
        lines.append("| :--- | :---: | :---: | :---: | :---: | :--- | :--- |")
        for s in scripts:
            away = str(s.get("away_team") or "AWAY").upper()
            home = str(s.get("home_team") or "HOME").upper()
            matchup = str(s.get("matchup") or f"{away} @ {home}")
            away_sc = float(s.get("away_score") or 21.0)
            home_sc = float(s.get("home_score") or 21.0)
            h_spread = float(s.get("home_spread") or 0.0)
            tot = float(s.get("total") or 44.0)
            s_lean = str(s.get("spread_lean") or "HOME")
            t_lean = str(s.get("total_lean") or "UNDER")
            backed = f"{away} {-h_spread:+.1f}" if s_lean == "AWAY" else f"{home} {h_spread:+.1f}"
            mism = "; ".join(str(x) for x in (s.get("mismatches") or [])) or "Balanced tape"
            fname = f"{slate_date}_{away}_at_{home}_master.md"
            lines.append(
                f"| **{matchup}** | `{s.get('script_type', 'COMPETITIVE')}` | {away} {away_sc:.0f} – {home} {home_sc:.0f} | "
                f"**{backed}** | **{t_lean} {tot:.1f}** | {mism} | `{fname}` |"
            )
        lines.append("")
    else:
        lines.append(f"_No scheduled NFL games on {slate_date}._")
        lines.append("")

    lines.extend(["## 2. Official Validated 6-Pillar Best Bets Card", ""])
    if validated:
        lines.append(
            "All six analytical pillars (`historical`, `opportunity`, `matchup`, `injury_weather`, `market`, `price`) verified on the game-day refresh with positive two-way devigged EV:"
        )
        lines.append("")
        lines.append(
            "| Rank | Matchup | Player | Market | Selection | Best Odds (Book) | Base P | Final P | Fair P | Edge | EV/u | Stake |"
        )
        lines.append(
            "| :---: | :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"
        )
        for idx, p in enumerate(validated, start=1):
            lines.append(
                f"| {idx} | {p.get('matchup')} | **{p.get('player_name')}** | `{p.get('market')}` | "
                f"**{p.get('position')} {p.get('line')}** | {_format_odds(p.get('best_odds'))} ({p.get('best_book')}) | "
                f"{float(p.get('base_p') or 0) * 100:.1f}% | **{float(p.get('final_p') or 0) * 100:.1f}%** | "
                f"{float(p.get('fair_p') or 0) * 100:.1f}% | +{float(p.get('edge') or 0) * 100:.1f}% | "
                f"{float(p.get('ev_per_unit') or 0):+.3f} | **{float(p.get('stake_fraction') or 0) * 100:.1f}%** |"
            )
        lines.append("")
    else:
        lines.append(
            "_0 VALIDATED picks on this slate snapshot (all candidates are PROVISIONAL awaiting game-day injury/weather lock or two-sided price verification)._"
        )
        lines.append("")

    lines.extend(["## 3. Top Provisional Value Candidates (0.0% Stake — Monitoring Gaps)", ""])
    if provisional:
        lines.append(
            "| Rank | Matchup | Player | Market | Selection | Best Odds (Book) | Final P | Fair P | Edge | EV/u | Blocking Pillar Gaps |"
        )
        lines.append(
            "| :---: | :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |"
        )
        for idx, p in enumerate(provisional[:20], start=1):
            gaps = ", ".join(str(g) for g in (p.get("gaps") or [])) or "-"
            lines.append(
                f"| {idx} | {p.get('matchup')} | {p.get('player_name')} | `{p.get('market')}` | "
                f"{p.get('position')} {p.get('line')} | {_format_odds(p.get('best_odds'))} ({p.get('best_book')}) | "
                f"{float(p.get('final_p') or 0) * 100:.1f}% | {float(p.get('fair_p') or 0) * 100:.1f}% | "
                f"+{float(p.get('edge') or 0) * 100:.1f}% | {float(p.get('ev_per_unit') or 0):+.3f} | `{gaps}` |"
            )
        lines.append("")
    else:
        lines.append("_No provisional picks recorded._")
        lines.append("")

    lines.extend(["## 4. Slate-Wide Matchup & Efficiency Signal Digest", ""])
    all_signals: list[tuple[str, Mapping[str, Any]]] = []
    for s in scripts:
        m_label = str(s.get("matchup") or f"{s.get('away_team')} @ {s.get('home_team')}")
        for sig in s.get("prop_signals") or []:
            if isinstance(sig, Mapping):
                all_signals.append((m_label, sig))
    if all_signals:
        lines.append(
            "| Matchup | Player / Unit | Team | Market | Side | Confidence | Tag | Rationale |"
        )
        lines.append("| :---: | :--- | :---: | :--- | :---: | :---: | :--- | :--- |")
        for m_label, sig in all_signals:
            lines.append(
                f"| {m_label} | **{sig.get('player_name') or sig.get('team')}** | {sig.get('team') or '-'} | "
                f"`{sig.get('market')}` | **{sig.get('side')}** | {sig.get('confidence')} | `{sig.get('tag')}` | {sig.get('reason')} |"
            )
        lines.append("")
    else:
        lines.append("_No slate-wide tape mismatch signals recorded._")
        lines.append("")

    lines.extend(
        [
            "## 5. Pipeline Deliverables & File Locations",
            "",
            f"- **Master Daily Slate Report:** `reports/{slate_date}_master_daily_report.md`",
            "- **Individual Matchup Master Reports:**",
        ]
    )
    if matchup_filenames:
        for fname in matchup_filenames:
            lines.append(f"  - `{fname}`")
    else:
        lines.append(f"  - `(No scheduled NFL matchups on {slate_date})`")
    lines.extend(
        [
            "- **Desktop Export:** `C:\\Users\\dasil\\OneDrive\\Desktop\\Today\\Fresh_Data\\NFL\\`",
            "- **Google Drive Export:** `G:\\My Drive\\today\\Fresh_Data\\NFL\\`",
            "- **End-of-Day Audit Registry:** `reports/audit_log/analysis_audit_log.jsonl`",
            "",
        ]
    )
    return "\n".join(lines)


def generate_nfl_master_reports_for_date(
    slate_date: str,
    *,
    normalized_dir: Path | None = None,
    reports_dir: Path | None = None,
    run_type: str = "scheduled",
    matchup_filter: tuple[str, str] | None = None,
    export_to_fresh_data: bool = True,
    print_summary: bool = True,
) -> dict[str, Any]:
    """Generate NFL Master Daily Slate Report + Individual Matchup Master Reports, export & log them."""
    norm_dir = (
        Path(normalized_dir) if normalized_dir else (REPO_ROOT / "data" / "NFL" / "normalized")
    )
    default_rep_dir = REPO_ROOT / "reports" / "NFL"
    publish_dir = resolve_reports_dir(default_rep_dir)
    rep_dir = Path(reports_dir) if reports_dir else publish_dir
    rep_dir.mkdir(parents=True, exist_ok=True)

    # Also write to top-level reports/ when using the repo's default reports/NFL directory
    root_reports_dir: Path | None = None
    try:
        if rep_dir.resolve() == default_rep_dir.resolve():
            root_reports_dir = REPO_ROOT / "reports"
            root_reports_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        root_reports_dir = None

    # Export to real Desktop/Drive Fresh_Data and register in the audit ledger only for a real
    # publish: the repo's default reports/NFL, or the folder OUTLIER_NFL_REPORTS_DIR redirects it
    # to (scheduled runs publish there so they never dirty the canonical checkout). A caller that
    # names its own reports_dir -- tests, ad-hoc runs -- stays off Desktop/Drive and out of the
    # ledger, which is what the old "equals reports/NFL" check was really guarding.
    try:
        is_canonical_reports = rep_dir.resolve() in {
            publish_dir.resolve(),
            default_rep_dir.resolve(),
        }
    except OSError:
        is_canonical_reports = root_reports_dir is not None
    # A real publishing run writes to where this repo publishes: the default reports/NFL, or the
    # OUTLIER_NFL_REPORTS_DIR folder the scheduled tasks set. Both must register in the audit
    # ledger the nightly postgame audit reads; a sandbox or test reports_dir must not.
    is_published_run = is_canonical_reports
    do_export = export_to_fresh_data and is_canonical_reports

    scripts = _unwrap_records(safe_read_json(norm_dir / f"nfl_matchup_scripts_{slate_date}.json"))
    games = _unwrap_records(safe_read_json(norm_dir / f"nfl_games_{slate_date}.json"))
    calibrated_props = _unwrap_records(
        safe_read_json(norm_dir / f"nfl_calibrated_props_{slate_date}.json")
    )
    weather_raw = safe_read_json(norm_dir / f"nfl_weather_{slate_date}.json")
    weather_by_event = (weather_raw.get("records") if isinstance(weather_raw, dict) else {}) or {}
    best_bets_payload = safe_read_json(norm_dir / f"nfl_best_bets_{slate_date}.json")
    if not isinstance(best_bets_payload, dict):
        best_bets_payload = {}
    summary_payload = safe_read_json(norm_dir / f"summary_{slate_date}.json")
    if not isinstance(summary_payload, dict):
        summary_payload = {}

    env_by_event = {str(g.get("event_id")): g for g in games if g.get("event_id")}
    all_picks = [p for p in (best_bets_payload.get("picks") or []) if isinstance(p, dict)]

    # Synthesize fallback script entries if games exist without matchup_scripts
    if not scripts and games:
        for g in games:
            away = str(g.get("away_team") or "AWAY").upper()
            home = str(g.get("home_team") or "HOME").upper()
            scripts.append(
                {
                    "event_id": g.get("event_id"),
                    "matchup": g.get("matchup") or f"{away} @ {home}",
                    "away_team": away,
                    "home_team": home,
                    "script_type": "COMPETITIVE",
                    "spread_lean": "HOME",
                    "total_lean": "UNDER",
                    "home_score": 22.0,
                    "away_score": 20.0,
                    "home_spread": float(g.get("primary_spread_line") or 0.0),
                    "total": float(g.get("primary_total_line") or 44.0),
                    "mismatches": [],
                    "prop_signals": [],
                    "notes": [],
                }
            )

    matchup_filenames: list[str] = []
    written_matchup_paths: list[str] = []

    for script in scripts:
        away = str(script.get("away_team") or "AWAY").strip().upper()
        home = str(script.get("home_team") or "HOME").strip().upper()
        if matchup_filter is not None:
            f_away, f_home = matchup_filter[0].upper(), matchup_filter[1].upper()
            if (away, home) != (f_away, f_home):
                continue

        event_id = str(script.get("event_id") or "")
        env = env_by_event.get(event_id) or {}
        m_picks = [
            p
            for p in all_picks
            if (event_id and str(p.get("event_id")) == event_id)
            or (str(p.get("matchup") or "").upper() == f"{away} @ {home}")
        ]
        m_props = [
            p
            for p in calibrated_props
            if (event_id and str(p.get("event_id")) == event_id)
            or (str(p.get("team") or "").upper() in {away, home})
        ]
        w_info = weather_by_event.get(event_id) if isinstance(weather_by_event, dict) else None

        md_text = render_nfl_matchup_master_markdown(
            slate_date=slate_date,
            script=script,
            env=env,
            matchup_picks=m_picks,
            calibrated_props=m_props,
            weather=w_info if isinstance(w_info, Mapping) else None,
        )
        fname = f"{slate_date}_{away}_at_{home}_master.md"
        matchup_filenames.append(fname)

        out_path = rep_dir / fname
        out_path.write_text(md_text, encoding="utf-8")
        if root_reports_dir is not None:
            (root_reports_dir / fname).write_text(md_text, encoding="utf-8")
        written_matchup_paths.append(str(out_path))

        # Build picks summary for audit ledger
        picks_for_audit: list[dict[str, Any]] = []
        h_spread = float(script.get("home_spread") or 0.0)
        s_lean = str(script.get("spread_lean") or "HOME")
        t_lean = str(script.get("total_lean") or "UNDER")
        tot_line = float(script.get("total") or 44.0)
        picks_for_audit.append(
            {
                "selection": f"{away} {-h_spread:+.1f}"
                if s_lean == "AWAY"
                else f"{home} {h_spread:+.1f}",
                "market": "SPREAD",
                "line": -h_spread if s_lean == "AWAY" else h_spread,
                "side": s_lean,
                "odds": "-110",
                "confidence": "MODEL_LEAN",
            }
        )
        picks_for_audit.append(
            {
                "selection": f"{t_lean} {tot_line:.1f}",
                "market": "TOTAL",
                "line": tot_line,
                "side": t_lean,
                "odds": "-110",
                "confidence": "MODEL_LEAN",
            }
        )
        for vp in m_picks:
            if vp.get("verdict") == "VALIDATED":
                picks_for_audit.append(
                    {
                        "selection": f"{vp.get('player_name')} {vp.get('position')} {vp.get('line')} {vp.get('market')}",
                        "player_name": vp.get("player_name"),
                        "team": vp.get("team"),
                        "market": vp.get("market"),
                        "line": vp.get("line"),
                        "side": vp.get("position"),
                        "odds": f"{_format_odds(vp.get('best_odds'))} ({vp.get('best_book')})",
                        "stake_u": f"{float(vp.get('stake_fraction') or 0) * 100:.1f}%",
                        "confidence": "VALIDATED",
                    }
                )
        for sig in script.get("prop_signals") or []:
            if isinstance(sig, Mapping):
                picks_for_audit.append(
                    {
                        "selection": f"{sig.get('player_name') or sig.get('team')} {sig.get('side')} {sig.get('market')}",
                        "player_name": sig.get("player_name"),
                        "team": sig.get("team"),
                        "market": sig.get("market"),
                        "line": None,
                        "side": sig.get("side"),
                        "odds": str(sig.get("tag") or "SIGNAL"),
                        "confidence": str(sig.get("confidence") or "MEDIUM"),
                    }
                )

        if is_published_run:
            audit_logger.log_report_generation(
                slate_date=slate_date,
                sport="NFL",
                repo="outlier",
                run_type=run_type,
                report_kind="matchup_master",
                matchup=f"{away} @ {home}",
                away_team=away,
                home_team=home,
                report_path=out_path,
                repo_root=REPO_ROOT,
                picks_summary=picks_for_audit,
                model_projection={
                    "away_score": script.get("away_score"),
                    "home_score": script.get("home_score"),
                    "spread_lean": s_lean,
                    "total_lean": t_lean,
                    "home_spread": h_spread,
                    "total": tot_line,
                },
                export_to_fresh_data=do_export,
            )

    # Always generate/update the Master Daily Slate Report as well
    all_matchup_fnames = [
        f"{slate_date}_{str(s.get('away_team') or 'AWAY').upper()}_at_{str(s.get('home_team') or 'HOME').upper()}_master.md"
        for s in scripts
    ]
    master_md = render_nfl_master_daily_report(
        slate_date=slate_date,
        scripts=scripts,
        best_bets_payload=best_bets_payload,
        matchup_filenames=all_matchup_fnames,
        summary_payload=summary_payload,
    )
    master_fname = f"{slate_date}_master_daily_report.md"
    master_out = rep_dir / master_fname
    master_out.write_text(master_md, encoding="utf-8")
    if root_reports_dir is not None:
        (root_reports_dir / master_fname).write_text(master_md, encoding="utf-8")

    validated_slate_picks = [
        {
            "selection": f"{vp.get('player_name')} {vp.get('position')} {vp.get('line')} {vp.get('market')} ({vp.get('matchup')})",
            "market": vp.get("market"),
            "line": vp.get("line"),
            "side": vp.get("position"),
            "odds": f"{_format_odds(vp.get('best_odds'))} ({vp.get('best_book')})",
            "stake_u": f"{float(vp.get('stake_fraction') or 0) * 100:.1f}%",
            "confidence": "VALIDATED",
        }
        for vp in all_picks
        if vp.get("verdict") == "VALIDATED"
    ]

    if is_published_run:
        audit_logger.log_report_generation(
            slate_date=slate_date,
            sport="NFL",
            repo="outlier",
            run_type=run_type,
            report_kind="master_daily_slate",
            matchup="SLATE",
            away_team="ALL",
            home_team="ALL",
            report_path=master_out,
            repo_root=REPO_ROOT,
            picks_summary=validated_slate_picks,
            model_projection={"games_count": len(scripts)},
            export_to_fresh_data=do_export,
        )

    if print_summary and is_published_run:
        if root_reports_dir is not None:
            master_report_rel = f"reports/{master_fname}"
        else:
            try:
                master_report_rel = master_out.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
            except ValueError:
                master_report_rel = str(master_out)
        audit_logger.print_deliverables_summary(
            sport="NFL",
            slate_date=slate_date,
            matchup_filenames=matchup_filenames if matchup_filter else all_matchup_fnames,
            # The top-level reports/ copy only exists for the default directory; name the file
            # that was actually written otherwise.
            master_report_rel=master_report_rel,
        )

    return {
        "slate_date": slate_date,
        "master_daily_report": str(master_out),
        "matchup_reports": written_matchup_paths,
        "matchup_filenames": matchup_filenames if matchup_filter else all_matchup_fnames,
    }
