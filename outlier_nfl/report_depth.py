"""Render evidence behind an NFL slate's market and prop decisions."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from outlier_nfl.alt_floors import RETAIL_BOOKS, compact_book
from outlier_nfl.alt_floors import american_to_implied as _quote_implied
from outlier_nfl.best_bets import PILLARS
from outlier_nfl.config import PROP_MONEYLINE, normalize_market
from outlier_nfl.roster import validate_analysis_text_for_roster_errors

DEPTH_FILENAME = "Matchup_Evidence.md"
BOOKS = RETAIL_BOOKS | {"HARDROCK"}
PILLAR_FIELDS = {
    "historical": ("l5_hit_rate", "l10_hit_rate", "season_hit_rate", "games_played_effective", "base_window"),
    "opportunity": ("usage_games", "usage_target_share", "usage_carry_share", "usage_targets_pg",
                    "usage_carries_pg", "ngs_volume_weeks", "ngs_volume_avg", "ngs_volume_last"),
    "matchup": ("opp_pass_epa_per_play_allowed", "opp_rush_epa_per_play_allowed", "opp_pressure_rate",
                "opp_defense_weeks", "ol_vs_dl_grade"),
    "injury_weather": ("player_team_identity_gate", "injury_confidence_gate"),
    "market": ("movement", "snapshots", "book_count"),
    "price": ("devig", "exchange_retail_gap_pts"),
}


def american_to_implied(odds: Any) -> float:
    """Break-even probability of a quote already known to be a valid American price."""
    implied = _quote_implied(odds)
    if implied is None:
        raise ValueError(f"invalid American price in report data: {odds!r}")
    return implied


def _md(value):
    return str(value).replace("|", r"\|").replace("\n", " ").replace("\r", "").strip()


def _by_event(rows):
    found = defaultdict(list)
    for row in rows:
        found[row.get("event_id")].append(row)
    return found


def _offers(row):
    return {
        compact_book(b["book"]): b["odds"] for b in row.get("books", ())
        if compact_book(b["book"]) in BOOKS
        and isinstance(b.get("odds"), int) and abs(b["odds"]) >= 100
    }


def _quote(offers):
    if not offers:
        return "—"
    book, odds = max(offers.items(), key=lambda pair: (pair[1], pair[0]))
    return f"{book} {odds:+d}"


def _pair(left, right):
    paired = sorted(left.keys() & right.keys())
    if not paired:
        return "—"
    book = paired[0]
    p, q = american_to_implied(left[book]), american_to_implied(right[book])
    return f"{book} {p/(p+q):.1%} / {q/(p+q):.1%}"


def _market_pairs(rows, script):
    lines = {(r["market"], r["position"], r.get("team"), r.get("line")): r
             for r in rows if r.get("scope") == "full_game"
             and (r["market"] != "ML" or normalize_market(r.get("proposition")) == PROP_MONEYLINE)}
    home, away = script["home_team"], script["away_team"]
    spread = script["home_spread"]
    total = script["total"] if script.get("total_source") != "default" else None
    result = [
        ("Moneyline (home / away)", ("ML", "HOME", home, 0), ("ML", "AWAY", away, 0)),
        ("Spread (home / away)", ("SPREAD", "HOME", home, spread), ("SPREAD", "AWAY", away, -spread)),
        ("Game total (over / under)", ("TOTAL", "OVER", None, total), ("TOTAL", "UNDER", None, total)),
    ]
    for team in (home, away):
        totals = [r for r in lines.values() if r.get("market_type") == "TEAM_PROP"
                  and r["market"] == "POINTS" and r.get("team") == team and r["position"] == "OVER"
                  and r.get("line") is not None and _offers(r)]
        if totals:
            # Pick the retail reference closest to even payout after requiring both sides.
            comparable = [r for r in totals if _offers(lines.get(("POINTS", "UNDER", team, r["line"]), {}))]
            if comparable:
                main = min(comparable, key=lambda r: min(abs(american_to_implied(n)-0.5) for n in _offers(r).values()))
                result.append((f"{team} total (over / under)", ("POINTS", "OVER", team, main["line"]),
                               ("POINTS", "UNDER", team, main["line"])))
    for label, k1, k2 in result:
        left, right = lines.get(k1, {}), lines.get(k2, {})
        a, b = _offers(left), _offers(right)
        if a or b:
            yield (label, _md(left.get("selection", "—")), _quote(a),
                   _md(right.get("selection", "—")), _quote(b), _pair(a, b))


def _prop_key(r, position=None):
    return (r.get("event_id"), r.get("player_id"), r.get("team"), r["market"],
            r.get("scope"), r.get("line"), position or r.get("position"))


def _eligible_prop(row):
    return (row.get("scope") == "full_game" and row.get("player_id") and row.get("team")
            and isinstance(row.get("line"), (int, float))
            and not (row.get("position") in {"UNDER", "NO"}
                     and {"TD", "TOUCHDOWN", "TOUCHDOWNS"} & set(row["market"].split("_"))))


def _prop_title(row):
    return f"{row['player_name']} ({row['team']}), {row['market']} {row['position']} {row['line']:g}"


def _prop_notes(picks, prop_quotes):
    # Prefer rows with more verified pillars over raw edge. Match the exact
    # event, player, side, threshold and scope before showing retail fallback.
    kept = []
    for row in picks:
        if row["verdict"] not in {"VALIDATED", "PROVISIONAL"} or not _eligible_prop(row):
            continue
        quotes = prop_quotes.get(_prop_key(row), {})
        if not quotes:
            continue
        pillars = row.get("pillars") or {}
        verified = sum(pillars.get(p, {}).get("status") == "VERIFIED" for p in PILLARS)
        kept.append((verified, row, quotes))
    selected = set()
    for _, row, quotes in sorted(kept, key=lambda item: (-item[0], item[1].get("rank") or float("inf"))):
        if row["market"] in selected:
            continue
        title = _prop_title(row)
        if validate_analysis_text_for_roster_errors(title):
            continue
        selected.add(row["market"])
        ranked_quotes = sorted(quotes.items(), key=lambda p: (p[1], p[0]), reverse=True)
        book, odds = ranked_quotes[0]
        opposite = {"OVER": "UNDER", "UNDER": "OVER"}.get(row.get("position"))
        pair = prop_quotes.get(_prop_key(row, opposite), {}) if opposite else {}
        no_vig = _pair({book: odds}, pair)
        yield f"### {_md(title)}"
        yield (f"Engine status **{row['verdict']}**. Retail snapshot **{book} {odds:+d}**, "
               f"{len(quotes)} retail book(s) at the exact side and line, break-even {american_to_implied(odds):.1%}. "
               f"Same-book no-vig (selection / opposite) {no_vig}. Report stake **0.00 units**.")
        if len(ranked_quotes) > 1:
            other, fallback = ranked_quotes[1]
            increase = 100 * (american_to_implied(fallback) - american_to_implied(odds))
            yield f"Exact-line retail fallback {other} {fallback:+d} raises break-even by {increase:.2f} percentage points."
        yield ""
        yield "| Trace pillar | Status | Evidence |"
        yield "|---|---|---|"
        for p in PILLARS:
            data = (row.get("pillars") or {}).get(p, {})
            evidence = data.get("evidence") or {}
            items = [f"{k.replace('_', ' ')} {evidence[k]}" for k in PILLAR_FIELDS[p] if evidence.get(k) is not None]
            notes = [n for n in data.get("notes", [])[:1] if not validate_analysis_text_for_roster_errors(str(n))]
            status = data.get("status", "MISSING")
            yield f"| {p.replace('_', ' ')} | {status} | {_md(', '.join(items + notes) or 'Unavailable')} |"
        yield ""
        yield "Gaps to recheck: " + _md(", ".join(row.get("gaps") or []) or "none recorded by trace") + "."
        yield ""
        if len(selected) == 2:
            break


def render_matchup_evidence(*, run_id, as_of, started_at, mode, scripts, game_lines, props,
                            picks, weather, simulations, rosters, external_metrics):
    """Render each captured event with market, personnel, scenarios and candidate evidence."""
    game_by_event, prop_by_event, picks_by_event = map(_by_event, (game_lines, props, picks))
    weather_by_event = {r["event_id"]: r for r in weather}
    sim_by_event = {r["event_id"]: r for r in simulations}
    historical_schedule = {r["game_id"]: r for r in external_metrics
                           if r.get("source") == "schedule" and r.get("game_id")}
    lines = [
        "# NFL matchup evidence", "",
        f"Run {run_id} ({mode}). Run started {started_at}. Analysis cutoff {as_of}. "
        "The run clock does not establish an exact book quote time or current availability.", "",
        "Research and candidate diagnostics carry zero stakes. The master bet card controls official eligibility.", "",
        "Evidence status comes from the engine trace. A paired no-vig price describes a market reference. "
        "Period distributions, weather stress tests, and portfolio downside require separate evidence.", "",
    ]
    for s in scripts:
        eid, home, away = s["event_id"], s["home_team"], s["away_team"]
        w = weather_by_event.get(eid, {})
        drive_receipt = sim_by_event.get(eid, {})
        samples = drive_receipt.get("historical_games") or {}
        lines += [f"## {away} @ {home}", "", "### Market and personnel", "",
                  "| Market | First side | Best retail | Second side | Best retail | Same-book no-vig |",
                  "|---|---|---|---|---|---|"]
        pairs = list(_market_pairs(game_by_event[eid], s))
        lines += ["| " + " | ".join(row) + " |" for row in pairs]
        if not pairs:
            lines.append("| — | No matched retail references | — | — | — | — |")
        lines.append("")
        for team in (away, home):
            roster = rosters.get(team, {})
            qb = roster.get("starting_qb")
            lines.append(f"- **{team} QB** {_md(qb or 'Unavailable')} "
                         f"({_md(roster.get('starting_qb_status') or 'unverified')}, "
                         f"{_md(roster.get('starting_qb_source') or 'no source')}).")
            historical_qbs = [
                r.get(f"{side}_qb_name") for game in samples.get(team, [])
                if (r := historical_schedule.get(game))
                for side in ("home", "away") if r.get(f"{side}_team") == team
            ]
            known = [name for name in historical_qbs if name]
            if qb and known:
                starts = sum(qb.casefold() == name.casefold() for name in known)
                lines.append(f"  Listed QB in {starts}/{len(known)} covered same-team schedule records. "
                             "Participation and attempts need separate game-log evidence.")
        if w:
            weather_fields = (("temp_f", "°F"), ("wind_mph", "mph sustained"),
                              ("gust_mph", "mph gusts"), ("precip_mm", "mm precipitation"))
            readings = ", ".join(f"{w[k]} {label}" for k, label in weather_fields if w.get(k) is not None)
            lines.append(f"- **Venue and weather** {_md(w.get('venue', 'unknown'))}, "
                         f"{_md(w.get('forecast_status', 'unknown'))}. {readings or 'No numeric forecast admitted.'}")
        else:
            lines.append("- **Venue and weather** No forecast admitted.")
        lines += ["", "### Tactical scenarios and regulation margins", ""]
        if s.get("mismatches"):
            lines += [f"- **Tape matchup** {_md(m)}." for m in s["mismatches"]]
        else:
            lines.append("- **Tape matchup** No admitted mismatch signal.")
        lines += [
            f"- **{home} ahead early** Watch {home} carry volume and {away} dropbacks if a lead develops.",
            "- **Competitive game** Check whether both offenses retain their neutral play mix.",
            f"- **{away} ahead early** Watch {away} carry volume and {home} dropbacks if the script flips.",
        ]
        simulation = drive_receipt.get("simulation") or {}
        scores = simulation.get("joint_regulation_scores") or []
        n = sum(c for _, _, c in scores)
        if n:
            home_clear = sum(c for h, a, c in scores if h-a >= 9)/n
            away_clear = sum(c for h, a, c in scores if a-h >= 9)/n
            lines.append(f"- **Regulation margins** {home} by 9+ {home_clear:.1%}, "
                         f"within 8 points or tied {1-home_clear-away_clear:.1%}, {away} by 9+ {away_clear:.1%}. "
                         "These are final regulation margins. Drive sequence and player outcomes are unavailable.")
            if home in samples and away in samples:
                lines.append(f"- **Admitted drive history** {away} {len(samples[away])} team games, "
                             f"{home} {len(samples[home])} team games.")
        else:
            lines.append("- **Regulation margins** Simulation unavailable.")
        lines += ["", "### Candidate evidence and recheck", ""]
        prop_quotes: dict[Any, dict[Any, Any]] = {}
        for row in prop_by_event[eid]:
            if row.get("scope") == "full_game" and row.get("player_id") and row.get("team"):
                prop_quotes.setdefault(_prop_key(row), {}).update(_offers(row))
        verdicts = Counter(row.get("verdict") for row in picks_by_event[eid])
        lines.append(f"Engine trace: {verdicts['VALIDATED']} validated, {verdicts['PROVISIONAL']} provisional, "
                     f"{verdicts['REJECTED']} rejected.")
        reasons = Counter(g for r in picks_by_event[eid] if r.get("verdict") != "VALIDATED" for g in set(r.get("gaps") or []))
        if reasons:
            lines.append("Most common overlapping gaps: " + ", ".join(f"{_md(k)} ({v})" for k, v in reasons.most_common(4)) + ".")
        lines.append("")
        notes = list(_prop_notes(picks_by_event[eid], prop_quotes))
        lines += notes or ["No retail-priced candidate with an exact trace and quote match.", ""]
        for row in picks_by_event[eid]:
            if (row.get("verdict") == "REJECTED" and _eligible_prop(row)
                    and prop_quotes.get(_prop_key(row)) and row.get("gaps")):
                title = _prop_title(row)
                if not validate_analysis_text_for_roster_errors(title):
                    lines += [f"**Rejected example** {_md(title)}. Trace gaps: "
                              f"{_md(', '.join(row['gaps']))}.", ""]
                    break
        lines += ["Recheck final personnel and weather, the exact retail price, and settlement scope. "
                  "An alternate floor or parlay requires its own executable quote and validation.", ""]
    # Check standalone sections so roster attribution is evaluated at its own scope.
    for section in "\n".join(lines).split("\n## "):
        errors = validate_analysis_text_for_roster_errors(section)
        if errors:
            raise ValueError(f"Matchup evidence roster validation: {errors}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Regenerate matchup evidence from an existing NFL run bundle.")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads((args.run_dir / "manifest.json").read_text(encoding="utf-8"))
    indexed = {row["name"]: row for row in manifest["artifacts"]}

    def load(name):
        filename = f"{name}.json"
        if filename not in indexed:
            return {}
        data = (args.run_dir / filename).read_bytes()
        record = indexed[filename]
        if len(data) != record["bytes"] or hashlib.sha256(data).hexdigest() != record["sha256"]:
            raise ValueError(f"Run bundle digest mismatch for {filename}")
        content = json.loads(data)
        if content.get("run_id", manifest["run_id"]) != manifest["run_id"]:
            raise ValueError(f"Mismatched internal run ID in {filename}")
        return content

    summary = load("summary")
    if summary["run_id"] != manifest["run_id"]:
        raise ValueError("Run summary and manifest IDs disagree")
    report = render_matchup_evidence(
        run_id=summary["run_id"], as_of=summary["as_of_utc"],
        started_at=summary["timestamp_utc"], mode=summary["run_mode"],
        scripts=load("nfl_matchup_scripts")["records"], game_lines=load("nfl_games").get("records", []),
        props=load("nfl_props").get("records", []), picks=load("nfl_best_bets").get("picks", []),
        weather=load("nfl_weather").get("records", []), simulations=load("nfl_drive_simulations").get("records", []),
        rosters=load("nfl_rosters").get("rosters", {}),
        external_metrics=load("nfl_external_metrics").get("records", []),
    )
    with args.out.open("x", encoding="utf-8") as target:
        target.write(report)


if __name__ == "__main__":
    main()
