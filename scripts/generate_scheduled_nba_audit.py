"""Audit the immutable, scheduled NBA research baseline for one Eastern slate."""
import argparse
import csv
import hashlib
import io
import json
import os
from tempfile import NamedTemporaryFile
import re
import statistics
import sys
from pathlib import Path

from urllib.request import urlopen

SKILL_SCRIPTS = Path.home() / ".gemini/config/skills/nba-master-betting-pipeline/scripts"
sys.path.insert(0, str(SKILL_SCRIPTS))
from pregame_report_export import TEAM_CODES  # noqa: E402
from verify_pregame_delivery import verify_delivery  # noqa: E402
from export_deliverables import DESKTOP_TODAY, DRIVE_TODAY  # noqa: E402

BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
MARKER = "<!-- scheduled-nba-research-baseline -->"


def fetch(path):
    with urlopen(f"{BASE}/{path}", timeout=20) as response:
        return json.load(response)


def value(report, label, suffix=""):
    match = re.search(rf"^- {re.escape(label)}: ([+-]?\d+(?:\.\d+)?){suffix}$", report, re.M)
    return float(match[1]) if match else None


def write_once(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() == data:
            return
        raise ValueError(f"Archived artifact differs: {path}")
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        stream.write(data)
    try:
        if os.name == "nt":
            staged.rename(path)
        else:
            os.link(staged, path)
    except FileExistsError:
        if path.read_bytes() != data:
            raise
    finally:
        staged.unlink(missing_ok=True)


def possession_estimates(box, teams):
    totals = {}
    for team in box.get("boxscore", {}).get("teams", []):
        metrics = {item["name"]: item.get("displayValue", "") for item in team["statistics"]}
        try:
            fga = int(metrics["fieldGoalsMade-fieldGoalsAttempted"].split("-")[1])
            fta = int(metrics["freeThrowsMade-freeThrowsAttempted"].split("-")[1])
            totals[team["team"]["id"]] = fga + 0.44 * fta - int(metrics["offensiveRebounds"]) + int(metrics["totalTurnovers"])
        except (KeyError, ValueError, IndexError):
            continue
    if all(t["team"]["id"] in totals for t in teams.values()):
        return statistics.mean(totals[t["team"]["id"]] for t in teams.values())
    return None


def audit(day, roots, feed=fetch):
    """Audit one slate. Returns the number of finals, or None when the NBA had no games that day."""
    # Ask the scoreboard first: an off day delivers nothing, so the delivery check below
    # would fail every such day. A fetch error or a payload without "events" still raises
    # and fails the audit, so an outage is never mistaken for an off day.
    board = feed(f"scoreboard?dates={day.replace('-', '')}&limit=100")
    if not board["events"]:
        return None
    receipt = verify_delivery(day, roots)
    source = Path(receipt["snapshot_paths"][0])
    originals = {name: (source / name).read_bytes() for name in receipt["sha256"]}
    if any(hashlib.sha256(data).hexdigest() != receipt["sha256"][name] for name, data in originals.items()):
        raise ValueError("Pregame snapshot changed during retrieval")
    games, raw = [], {}
    expected = {f"{day}_master_daily_report.md"}
    master = originals[f"{day}_master_daily_report.md"].decode()
    no_bets = MARKER in master and "**NO BET / 0.00u.**" in master
    for event in board["events"]:
        contest, = event["competitions"]
        teams = {t["homeAway"]: t for t in contest["competitors"]}
        away, home = tuple(TEAM_CODES.get(teams[s]["team"]["abbreviation"], teams[s]["team"]["abbreviation"])
                           for s in ("away", "home"))
        name = f"{day}_{away}_at_{home}_master.md"
        if name in expected:
            raise ValueError(f"Duplicate scheduled matchup: {away}@{home}")
        expected.add(name)
        report = originals[name].decode()
        no_bets &= MARKER in report and "**NO BET.**" in report
        row = dict(game=f"{away}@{home}", event=event["id"], status="PENDING",
                   projected_total=value(report, "Projected total"),
                   fair_home_spread=value(report, "Fair home spread"),
                   projected_possessions=value(report, "Projected possessions"),
                   actual_away=None, actual_home=None, actual_total=None, actual_home_margin=None,
                   total_error=None, winner_correct=None, estimated_possessions=None,
                   estimated_away_eff=None, estimated_home_eff=None)
        if contest["status"]["type"]["completed"]:
            box = feed(f"summary?event={event['id']}")
            header, = box["header"]["competitions"]
            scores = {t["homeAway"]: (t["team"]["id"], int(t["score"])) for t in header["competitors"]}
            if str(header["id"]) != str(event["id"]) or not header["status"]["type"]["completed"] or any(
                scores[s] != (teams[s]["team"]["id"], int(teams[s]["score"])) for s in scores
            ) or set(scores) != {"away", "home"}:
                raise ValueError(f"Final box score disagrees with scoreboard for {event['id']}")
            away_score, home_score = scores["away"][1], scores["home"][1]
            total, margin = away_score + home_score, home_score - away_score
            row.update(status="FINAL", actual_away=away_score, actual_home=home_score,
                       actual_total=total, actual_home_margin=margin)
            possessions = possession_estimates(box, teams)
            if possessions and possessions > 0:
                row.update(estimated_possessions=round(possessions, 2),
                           estimated_away_eff=round(100 * away_score / possessions, 2),
                           estimated_home_eff=round(100 * home_score / possessions, 2))
            if row["projected_total"] is not None:
                row["total_error"] = round(total - row["projected_total"], 2)
            if row["fair_home_spread"] is not None:
                row["winner_correct"] = (row["fair_home_spread"] < 0) == (margin > 0)
            raw[f"final_{event['id']}.json"] = json.dumps(box).encode()
        games.append(row)
    if not games or expected != originals.keys():
        raise ValueError("Pregame snapshot does not cover the exact completed-slate schedule")
    if not no_bets:
        raise ValueError("This automated auditor supports the scheduled zero-stake baseline only")
    final = [g for g in games if g["status"] == "FINAL"]
    if len(final) != len(games):
        raise ValueError(f"Pending slate: {len(games)-len(final)} of {len(games)} games await finals")
    errors = [abs(g["total_error"]) for g in final if g["total_error"] is not None]
    correct = [g["winner_correct"] for g in final if g["winner_correct"] is not None]
    sections = [
        ("Verified Results", "\n".join(f"- {g['game']} · {g['actual_away']}–{g['actual_home']} · total {g['actual_total']} · home margin {g['actual_home_margin']:+d}" for g in final)),
        ("Executive Verdict", f"{len(final)} finals. Winner direction {sum(correct)}/{len(correct)}. Total MAE " + (f"{statistics.mean(errors):.2f}." if errors else "unscored.")),
        ("Pick-by-Pick Scorecard", "Zero approved bets, 0 units staked. ROI undefined."),
        ("Internal Contradictions Audit", "The receipt matched the scheduled matchup set and the master and matchup reports agreed on no bet."),
        ("Correct Predictions & Why They Worked", ", ".join(g["game"] for g in final if g["winner_correct"] is True) or "No correct winner directions available."),
        ("Incorrect Predictions & Root Causes", (("Largest absolute total miss: " + max((g for g in final if g["total_error"] is not None), key=lambda g: abs(g["total_error"]))["game"] + ". ") if errors else "") + "Score errors alone do not establish a cause."),
        ("Pace & Efficiency Audit", "Possessions are estimated as FGA + 0.44 × FTA − ORB + turnovers, averaged over both teams. The scorecard compares projected and estimated possessions and shows points per 100 possessions for both teams."),
        ("Minutes & Usage Audit", "Final player box scores are preserved. The baseline contains no player minutes or usage forecasts."),
        ("Player Prop Performance Audit", "The baseline contains no approved or projected player props."),
        ("Market Price & CLV Analysis", "No approved wagers or independently verified closing prices were available."),
        ("Pipeline Error Attribution", "Claims about provider, model, or variance contributions require evidence beyond observed score errors."),
        ("New & Updated NBA Betting Rules", "No candidate passed historical validation in this run."),
        ("Updated Master Playbook — KEEP / CHANGE / REMOVE", "Keep the zero-stake research designation. No playbook changes."),
        ("Top 5 Priority Improvements", "Preserve dated source evidence, add verified closes, retain forecast precision, score projected possessions, and test changes on chronological holdouts."),
        ("Next-Game Pregame Checklist", "Match the slate and cutoff, verify snapshot hashes, and record market timestamps and approval status."),
        ("Final Lesson", "Use final-score errors to diagnose the forecast before proposing changes to betting behavior."),
        ("Exact Rules to Carry Forward", "Use immutable pre-tip evidence. Grade only verified finals. Require historical validation before activating changes."),
    ]
    report = f"# NBA Postgame Audit — {day}\n\n" + "\n\n".join(f"## {i}. {title}\n\n{body}" for i, (title, body) in enumerate(sections, 1)) + "\n"
    csv_stream = io.StringIO(newline="")
    writer = csv.DictWriter(csv_stream, fieldnames=list(games[0]))
    writer.writeheader()
    writer.writerows(games)
    version = hashlib.sha256(json.dumps(receipt["sha256"], sort_keys=True).encode()).hexdigest()[:12]
    for root in roots:
        output = root / f"Fresh_Data/NBA/05_Audits/{day}_{version}_scheduled"
        for name, data in originals.items():
            write_once(output / "originals" / name, data)
        for name, data in raw.items():
            write_once(output / name, data)
        write_once(output / "projection_errors.csv", csv_stream.getvalue().encode())
        write_once(output / "official_settlement_ledger.csv", b"game,selection,stake,grade,net_units\n")
        write_once(output / "postgame_audit.md", report.encode())
        write_once(output / "retrieval_manifest.json", json.dumps(receipt, indent=2).encode())
    return len(final)


def default_roots():
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from outlier_scrapers.publication_hold import DEFAULT_EXTRA_PATHS, publication_hold_active

    cfb_hold = Path(r"C:\Users\dasil\Dev\GitHub\cfb-analytics\docs\remediation\publication_hold.json")
    if publication_hold_active(repo_root, extra_paths=(*DEFAULT_EXTRA_PATHS, cfb_hold)):
        return (DESKTOP_TODAY,)
    return (DESKTOP_TODAY, DRIVE_TODAY)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--stage", nargs=2, type=Path)
    args = parser.parse_args()
    try:
        roots = tuple(args.stage) if args.stage else default_roots()
        finals = audit(args.date, roots)
        if finals is None:
            print(f"No NBA games scheduled for {args.date}; nothing to audit.")
        else:
            print(f"Completed audit of {finals} finals.")
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(3, f"NBA audit incomplete: {exc}\n")

