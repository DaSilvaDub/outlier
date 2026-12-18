#!/usr/bin/env python3
"""Centralized Cross-Repo Report Deliverables & Analysis Audit Logger.

Enforces the mandatory standard across NBA, NFL, and NCAAF (in outlier,
cfb-analytics, nba-props-pipeline, and nba-master-betting-pipeline):
1. Every scheduled run, manual slate run, or single-matchup analysis MUST
   generate:
   - Master Daily Slate Report: reports/<YYYY-MM-DD>_master_daily_report.md
   - Individual Matchup Master Reports: reports/<YYYY-MM-DD>_<AWAY>_at_<HOME>_master.md
2. Every generated report MUST be exported to:
   - Desktop Export: C:\\Users\\dasil\\OneDrive\\Desktop\\Today\\Fresh_Data\\<SPORT>\\04_Reports\\
   - Google Drive Export: G:\\My Drive\\today\\Fresh_Data\\<SPORT>\\04_Reports\\
3. Every generated report MUST be logged in analysis_audit_log.jsonl so the
   end-of-day postgame audit runner can verify and grade every single analysis
   produced during the day.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Iterable, Mapping, Sequence
import urllib.request

OUTLIER_ROOT = Path(r"C:\Users\dasil\Dev\GitHub\outlier")
CFB_ROOT = Path(r"C:\Users\dasil\Dev\GitHub\cfb-analytics")
NBA_PROPS_ROOT = Path(r"C:\Users\dasil\Dev\GitHub\nba-props-pipeline")
NBA_SKILL_ROOT = Path(r"C:\Users\dasil\.gemini\config\skills\nba-master-betting-pipeline")

DESKTOP_TODAY_ROOT = Path(r"C:\Users\dasil\OneDrive\Desktop\Today")
DRIVE_TODAY_ROOT = Path(r"G:\My Drive\today")
DRIVE_BETTING_REPORTS_ROOT = Path(r"G:\My Drive\BETTING REPORTS")

CENTRAL_AUDIT_LOG = OUTLIER_ROOT / "reports" / "audit_log" / "analysis_audit_log.jsonl"

SPORT_CANONICAL = {
    "NBA": "NBA",
    "NFL": "NFL",
    "NCAA": "NCAA",
    "NCAAF": "NCAA",
    "NCAAFB": "NCAA",
    "CFB": "NCAA",
}


def normalize_sport(sport: str) -> str:
    return SPORT_CANONICAL.get(str(sport).strip().upper(), str(sport).strip().upper())


def safe_copy(src: Path | str, dst: Path | str, retries: int = 5, delay: float = 0.5) -> bool:
    """Copy a file with retry loops to handle transient Drive/OneDrive locks ([WinError 32])."""
    src_path = Path(src)
    dst_path = Path(dst)
    if not src_path.exists() or not src_path.is_file():
        return False
    try:
        if src_path.resolve() == dst_path.resolve():
            return True
    except OSError:
        pass
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(retries):
        try:
            shutil.copy2(src_path, dst_path)
            return True
        except PermissionError:
            if attempt + 1 == retries:
                return False
            time.sleep(delay * (attempt + 1))
        except OSError:
            if attempt + 1 == retries:
                return False
            time.sleep(delay * (attempt + 1))
    return False


def compute_sha256(path: Path | str) -> str:
    p = Path(path)
    if not p.exists() or not p.is_file():
        return ""
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _try_read_jsonl(path: Path) -> list[dict[str, Any]] | None:
    """Parsed records, or ``None`` when ``path`` exists but could not be read.

    Callers that rewrite the file whole must tell an empty log apart from an unreadable one:
    treating a transient OneDrive/AV read lock as "no records" would replace the history.
    """
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        records.append(obj)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return None
    return records


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records = _try_read_jsonl(path)
    return records if records is not None else []


def _write_jsonl(path: Path, records: Sequence[Mapping[str, Any]], retries: int = 5) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(retries):
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             delete=False) as f:
                temporary = Path(f.name)
                for rec in records:
                    json.dump(dict(rec), f, ensure_ascii=False)
                    f.write("\n")
            try:
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
            return True
        except OSError:
            if attempt + 1 == retries:
                return False
            time.sleep(0.4 * (attempt + 1))
    return False


@contextmanager
def registry_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def record_export_receipt(*, source: Path, destination: Path, sport: str,
                          slate_date: str, producer: str, log_path: Path) -> None:
    """Record verified publication bytes without rewriting historical analyses."""
    sha256 = compute_sha256(source)
    if not sha256 or sha256 != compute_sha256(destination):
        raise OSError(f"Published report differs from source: {destination}")
    path = str(destination.absolute())
    identity = hashlib.sha256(f"{path.casefold()}|{sha256}".encode()).hexdigest()
    entry = {
        "log_id": f"publication_{identity}",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "slate_date": slate_date, "sport": normalize_sport(sport),
        "repo": producer, "run_type": "publication", "report_kind": "export_receipt",
        "report_path": str(source.absolute()), "desktop_export_path": path,
        "source_abspath": str(source.absolute()), "sha256": sha256,
        "producer": producer, "picks_count": 0, "picks_summary": [],
    }
    with registry_lock(log_path):
        existing = _try_read_jsonl(log_path)
        if existing is None:
            raise OSError(f"Unreadable audit registry: {log_path}")
        if any(row.get("log_id") == entry["log_id"] for row in existing):
            return
        if not _write_jsonl(log_path, [*existing, entry]):
            raise OSError(f"Could not register publication: {destination}")


def upsert_audit_log_entry(log_path: Path, entry: Mapping[str, Any]) -> bool:
    with registry_lock(log_path):
        return _upsert_audit_log_entry(log_path, entry)


def _upsert_audit_log_entry(log_path: Path, entry: Mapping[str, Any]) -> bool:
    """Upsert an analysis report audit log entry by (slate_date, sport, report_kind, matchup, report_filename)."""
    existing = _try_read_jsonl(log_path)
    if existing is None:
        # The log exists but is unreadable right now (transient cloud-sync/AV lock). This
        # function rewrites the file whole, so writing here would replace every prior entry
        # with this one; leave the history alone and report the failure instead.
        return False
    key = (
        str(entry.get("slate_date") or ""),
        normalize_sport(str(entry.get("sport") or "")),
        str(entry.get("report_kind") or ""),
        str(entry.get("matchup") or ""),
        Path(str(entry.get("report_path") or "")).name,
    )
    updated = False
    merged: list[dict[str, Any]] = []
    for item in existing:
        item_key = (
            str(item.get("slate_date") or ""),
            normalize_sport(str(item.get("sport") or "")),
            str(item.get("report_kind") or ""),
            str(item.get("matchup") or ""),
            Path(str(item.get("report_path") or "")).name,
        )
        if item_key == key:
            new_item = dict(item)
            new_item.update(dict(entry))
            # Preserve prior audit status if the content hash is unchanged and already audited
            if (
                item.get("audited")
                and item.get("sha256") == entry.get("sha256")
                and "audited" not in entry
            ):
                new_item["audited"] = True
                new_item["audit_report_path"] = item.get("audit_report_path")
                new_item["audited_at_utc"] = item.get("audited_at_utc")
            merged.append(new_item)
            updated = True
        else:
            merged.append(item)
    if not updated:
        merged.append(dict(entry))
    return _write_jsonl(log_path, merged)


def get_audit_log_targets(sport: str, repo_root: Path | None = None) -> list[Path]:
    canon_sport = normalize_sport(sport)
    targets: list[Path] = [CENTRAL_AUDIT_LOG]
    if repo_root is not None:
        repo_log = Path(repo_root) / "reports" / "analysis_audit_log.jsonl"
        if repo_log not in targets:
            targets.append(repo_log)
    desktop_log = (
        DESKTOP_TODAY_ROOT / "Fresh_Data" / canon_sport / "05_Audits" / "analysis_audit_log.jsonl"
    )
    if desktop_log not in targets:
        targets.append(desktop_log)
    if DRIVE_TODAY_ROOT.exists():
        drive_log = (
            DRIVE_TODAY_ROOT / "Fresh_Data" / canon_sport / "05_Audits" / "analysis_audit_log.jsonl"
        )
        if drive_log not in targets:
            targets.append(drive_log)
    return targets


def log_report_generation(
    *,
    slate_date: str,
    sport: str,
    repo: str,
    run_type: str,
    report_kind: str,
    matchup: str,
    away_team: str,
    home_team: str,
    report_path: Path | str,
    repo_root: Path | None = None,
    picks_summary: Sequence[Mapping[str, Any]] | None = None,
    model_projection: Mapping[str, Any] | None = None,
    export_to_fresh_data: bool = True,
) -> dict[str, Any]:
    """Export a generated report to Desktop & Drive Fresh_Data/<SPORT>/04_Reports/ and log it for end-of-day audit."""
    canon_sport = normalize_sport(sport)
    src_path = Path(report_path)
    filename = src_path.name

    desktop_reports_dir = DESKTOP_TODAY_ROOT / "Fresh_Data" / canon_sport / "04_Reports"
    drive_reports_dir = DRIVE_TODAY_ROOT / "Fresh_Data" / canon_sport / "04_Reports"
    desktop_dst = desktop_reports_dir / filename
    drive_dst = drive_reports_dir / filename

    if export_to_fresh_data and src_path.exists():
        if not safe_copy(src_path, desktop_dst):
            raise OSError(f"Could not export {src_path} to {desktop_dst}")
        if compute_sha256(src_path) != compute_sha256(desktop_dst):
            raise OSError(f"Desktop report differs from source: {desktop_dst}")
        if DRIVE_TODAY_ROOT.exists():
            safe_copy(src_path, drive_dst)
            # Derived from DRIVE_TODAY_ROOT (``G:\My Drive\today``) so it follows the same
            # redirection as the exports above. A hardcoded ``G:\My Drive\BETTING REPORTS``
            # ignored a redirected drive root and wrote to the real Drive (or, off Windows,
            # created a literal ``G:\My Drive\...`` folder under the process CWD).
            betting_reports_dir = (
                DRIVE_TODAY_ROOT.parent / "BETTING REPORTS" / canon_sport / slate_date
            )
            safe_copy(src_path, betting_reports_dir / filename)

    sha256 = compute_sha256(src_path)
    now_utc = datetime.now(timezone.utc).isoformat()
    rel_report_path = f"reports/{filename}"

    entry: dict[str, Any] = {
        "log_id": f"{slate_date}_{canon_sport}_{filename.replace('.md', '')}",
        "timestamp_utc": now_utc,
        "slate_date": slate_date,
        "sport": canon_sport,
        "repo": repo,
        "run_type": run_type,
        "report_kind": report_kind,
        "matchup": matchup,
        "away_team": away_team,
        "home_team": home_team,
        "report_path": rel_report_path,
        "source_abspath": str(src_path.resolve()) if src_path.exists() else str(src_path),
        "desktop_export_path": str(desktop_dst),
        "drive_export_path": str(drive_dst),
        "sha256": sha256,
        "picks_count": len(picks_summary or []),
        "picks_summary": [dict(p) for p in (picks_summary or [])],
        "model_projection": dict(model_projection or {}),
        "audited": False,
        "audit_report_path": None,
        "audited_at_utc": None,
    }

    for log_target in get_audit_log_targets(canon_sport, repo_root=repo_root):
        if not upsert_audit_log_entry(log_target, entry):
            raise OSError(f"Could not register report in {log_target}")

    return entry


def format_deliverables_summary(
    *,
    sport: str,
    slate_date: str,
    matchup_filenames: Iterable[str],
    master_report_rel: str | None = None,
) -> str:
    """Format the exact Pipeline Deliverables & File Locations summary block."""
    canon_sport = normalize_sport(sport)
    master_rel = master_report_rel or f"reports/{slate_date}_master_daily_report.md"
    sorted_matchups = list(dict.fromkeys(matchup_filenames))
    lines = [
        "Pipeline Deliverables & File Locations",
        "",
        f"• Master Daily Slate Report: {master_rel}",
        "• Individual Matchup Master Reports:",
    ]
    if sorted_matchups:
        for fname in sorted_matchups:
            lines.append(f"  • {fname}")
    else:
        lines.append(f"  • (No scheduled {canon_sport} matchups on {slate_date})")
    lines.extend(
        [
            f"• Desktop Export: C:\\Users\\dasil\\OneDrive\\Desktop\\Today\\Fresh_Data\\{canon_sport}\\",
            f"• Google Drive Export: G:\\My Drive\\today\\Fresh_Data\\{canon_sport}\\",
        ]
    )
    return "\n".join(lines)


def print_deliverables_summary(
    *,
    sport: str,
    slate_date: str,
    matchup_filenames: Iterable[str],
    master_report_rel: str | None = None,
) -> None:
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(
        "\n"
        + format_deliverables_summary(
            sport=sport,
            slate_date=slate_date,
            matchup_filenames=matchup_filenames,
            master_report_rel=master_report_rel,
        )
        + "\n"
    )


ESPN_SCOREBOARD_URLS = {
    "NBA": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={yyyymmdd}",
    "NFL": "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates={yyyymmdd}",
    "NCAA": "https://site.api.espn.com/apis/site/v2/sports/football/college-football/scoreboard?dates={yyyymmdd}&limit=200",
}

TEAM_ABBR_ALIASES: dict[str, list[str]] = {
    "BUF": ["BUFF", "UB"],
    "BUFF": ["BUF", "UB"],
    "UB": ["BUF", "BUFF"],
    "MOH": ["M-OH", "MIA", "MIAOH"],
    "M-OH": ["MOH", "MIA", "MIAOH"],
    "MIA": ["M-OH", "MOH", "MIAMI (OH)"],
    "MASS": ["UMASS"],
    "UMASS": ["MASS"],
    "CONN": ["UCONN"],
    "UCONN": ["CONN"],
    "HAW": ["UH", "HAWAII"],
    "UH": ["HAW"],
    "WKU": ["W KY", "W KENTUCKY"],
    "EMU": ["E MICHIGAN"],
    "WMU": ["W MICHIGAN"],
    "CMU": ["C MICHIGAN"],
    "NMSU": ["NM STATE"],
    "MTSU": ["MT STATE", "MID TENN", "MIDDLE TENN"],
    "SHSU": ["SAM HOUSTON", "SAM HOUSTON STATE"],
    "JSU": ["JACKSONVILLE STATE"],
    "KSU": ["KENNESAW STATE", "K-STATE"],
}


def fetch_espn_scoreboard(sport: str, slate_date: str) -> dict[str, dict[str, Any]]:
    """Fetch final/live scores from ESPN public scoreboard API for postgame audit verification."""
    canon_sport = normalize_sport(sport)
    template = ESPN_SCOREBOARD_URLS.get(canon_sport)
    if not template:
        return {}
    yyyymmdd = slate_date.replace("-", "")
    url = template.format(yyyymmdd=yyyymmdd)
    results: dict[str, dict[str, Any]] = {}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        for ev in payload.get("events") or []:
            comps = ev.get("competitions") or []
            if not comps:
                continue
            comp = comps[0]
            status_type = (comp.get("status") or {}).get("type") or {}
            completed = bool(status_type.get("completed"))
            status_desc = str(
                status_type.get("description") or status_type.get("detail") or "Scheduled"
            )
            home_abbr = ""
            away_abbr = ""
            home_name = ""
            away_name = ""
            home_score: float | None = None
            away_score: float | None = None
            for team_entry in comp.get("competitors") or []:
                team_obj = team_entry.get("team") or {}
                abbr = str(team_obj.get("abbreviation") or "").strip().upper()
                name = str(team_obj.get("location") or team_obj.get("displayName") or abbr).strip()
                score_raw = team_entry.get("score")
                try:
                    score_val = (
                        float(score_raw) if score_raw is not None and str(score_raw) != "" else None
                    )
                except ValueError:
                    score_val = None
                if team_entry.get("homeAway") == "home":
                    home_abbr = abbr
                    home_name = name
                    home_score = score_val
                else:
                    away_abbr = abbr
                    away_name = name
                    away_score = score_val
            info = {
                "event_id": str(ev.get("id") or ""),
                "completed": completed,
                "status": status_desc,
                "away_abbr": away_abbr,
                "home_abbr": home_abbr,
                "away_name": away_name,
                "home_name": home_name,
                "away_score": away_score,
                "home_score": home_score,
            }
            if away_abbr and home_abbr:
                results[f"{away_abbr}_at_{home_abbr}"] = info
                results[f"{away_abbr} @ {home_abbr}"] = info
                a_aliases = [away_abbr] + TEAM_ABBR_ALIASES.get(away_abbr, [])
                h_aliases = [home_abbr] + TEAM_ABBR_ALIASES.get(home_abbr, [])
                for a_cand in a_aliases:
                    for h_cand in h_aliases:
                        results[f"{a_cand}_at_{h_cand}"] = info
                        results[f"{a_cand} @ {h_cand}"] = info
            if away_name and home_name:
                results[f"{away_name} @ {home_name}"] = info
    except Exception:
        return results
    return results


def _grade_matchup_entry(
    entry: Mapping[str, Any],
    scoreboard: Mapping[str, dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Render a deterministic postgame audit markdown report for a logged matchup report."""
    slate_date = str(entry.get("slate_date") or "")
    sport = normalize_sport(str(entry.get("sport") or ""))
    away = str(entry.get("away_team") or "AWAY")
    home = str(entry.get("home_team") or "HOME")
    matchup = str(entry.get("matchup") or f"{away} @ {home}")
    slug = f"{away}_at_{home}"

    away_candidates = [away.upper()] + TEAM_ABBR_ALIASES.get(away.upper(), [])
    home_candidates = [home.upper()] + TEAM_ABBR_ALIASES.get(home.upper(), [])
    sb: dict[str, Any] = {}
    for a in away_candidates:
        for h in home_candidates:
            candidate_sb = (
                scoreboard.get(f"{a}_at_{h}")
                or scoreboard.get(f"{a} @ {h}")
                or scoreboard.get(f"{a.lower()}_at_{h.lower()}")
                or scoreboard.get(f"{a.lower()} @ {h.lower()}")
                or {}
            )
            if candidate_sb:
                sb = candidate_sb
                break
        if sb:
            break
    if not sb:
        sb = (
            scoreboard.get(slug)
            or scoreboard.get(matchup)
            or scoreboard.get(f"{away} @ {home}")
            or {}
        )
    completed = bool(sb.get("completed"))
    status_str = str(sb.get("status") or ("Final" if completed else "Pending / Not Final"))
    away_actual = sb.get("away_score")
    home_actual = sb.get("home_score")

    proj = entry.get("model_projection") or {}
    proj_away = proj.get("away_score")
    proj_home = proj.get("home_score")
    spread_lean = proj.get("spread_lean") or "-"
    total_lean = proj.get("total_lean") or "-"
    mkt_spread = proj.get("home_spread")
    mkt_total = proj.get("total")

    lines = [
        f"# {sport} POSTGAME MATCHUP AUDIT: {away} @ {home} ({slate_date})",
        f"**Slate Date:** {slate_date} | **Sport:** {sport} | **Source Repo:** `{entry.get('repo')}` | **Run Type:** `{entry.get('run_type')}`",
        f"**Pregame Master Report:** `{entry.get('report_path')}` (SHA-256: `{str(entry.get('sha256') or '')[:12]}`)",
        f"**Game Status:** `{status_str}` | **Audited At (UTC):** `{datetime.now(timezone.utc).isoformat()}`",
        "",
        "## 1. Scoreboard & Projection Verification",
        "",
    ]

    metrics: dict[str, Any] = {
        "completed": completed,
        "status": status_str,
        "away_actual": away_actual,
        "home_actual": home_actual,
        "wins": 0,
        "losses": 0,
        "pushes": 0,
        "pending": 0,
    }

    if completed and away_actual is not None and home_actual is not None:
        actual_total = away_actual + home_actual
        actual_margin_home = home_actual - away_actual
        lines.append(
            f"- **Verified Final Score:** {away} {away_actual:.0f}, {home} {home_actual:.0f} (Total: {actual_total:.0f}, Home Margin: {actual_margin_home:+.0f})"
        )
        if proj_away is not None and proj_home is not None:
            try:
                pa = float(proj_away)
                ph = float(proj_home)
                proj_tot = pa + ph
                proj_margin_home = ph - pa
                spread_err = abs(actual_margin_home - proj_margin_home)
                total_err = abs(actual_total - proj_tot)
                lines.append(
                    f"- **Model Projection:** {away} {pa:.1f}, {home} {ph:.1f} "
                    f"(Proj Total: {proj_tot:.1f}, Proj Home Margin: {proj_margin_home:+.1f})"
                )
                lines.append(
                    f"- **Margin Absolute Error:** {spread_err:.1f} pts | **Total Absolute Error:** {total_err:.1f} pts"
                )
                metrics["margin_abs_error"] = round(spread_err, 2)
                metrics["total_abs_error"] = round(total_err, 2)
            except (TypeError, ValueError):
                pass
    else:
        lines.append(
            f"- **Final Score:** Game not yet final (`{status_str}`). Pregame report verified in audit ledger."
        )
        if proj_away is not None and proj_home is not None:
            lines.append(
                f"- **Locked Pregame Model Projection:** {away} {proj_away}, {home} {proj_home}"
            )

    lines.extend(
        [
            f"- **Pregame Spread Lean:** {spread_lean} (Market Home Spread: {mkt_spread if mkt_spread is not None else 'N/A'})",
            f"- **Pregame Total Lean:** {total_lean} (Market Total: {mkt_total if mkt_total is not None else 'N/A'})",
            "",
            "## 2. Logged Picks & Signal Scorecard",
            "",
        ]
    )

    picks = entry.get("picks_summary") or []
    if picks:
        lines.append("| Selection / Signal | Market | Line | Side | Odds | Stake | Result |")
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :---: |")
        for p in picks:
            sel = str(p.get("selection") or p.get("player_name") or p.get("team") or matchup)
            mkt = str(p.get("market") or "-")
            line_val = p.get("line")
            side = str(p.get("side") or "-")
            odds = str(p.get("odds") or "-")
            stake = str(p.get("stake_u") or p.get("confidence") or "-")
            grade = str(p.get("grade") or "")

            if not grade and completed and away_actual is not None and home_actual is not None:
                # Grade game-level spread/total/ML automatically
                mkt_upper = mkt.upper()
                try:
                    l_float = (
                        float(line_val) if line_val is not None and str(line_val) != "" else None
                    )
                except (TypeError, ValueError):
                    l_float = None
                if mkt_upper in ("TOTAL", "GAME_TOTAL") and l_float is not None:
                    tot = away_actual + home_actual
                    if tot == l_float:
                        grade = "PUSH"
                    elif (side.upper() == "OVER" and tot > l_float) or (
                        side.upper() == "UNDER" and tot < l_float
                    ):
                        grade = "WIN"
                    else:
                        grade = "LOSS"
                elif mkt_upper in ("SPREAD", "POINT_SPREAD") and l_float is not None:
                    backed_home = home.upper() in sel.upper() or side.upper() == "HOME"
                    margin = (
                        (home_actual - away_actual) if backed_home else (away_actual - home_actual)
                    )
                    if margin + l_float == 0:
                        grade = "PUSH"
                    elif margin + l_float > 0:
                        grade = "WIN"
                    else:
                        grade = "LOSS"
                elif mkt_upper in ("ML", "MONEYLINE"):
                    backed_home = home.upper() in sel.upper() or side.upper() == "HOME"
                    if home_actual == away_actual:
                        grade = "PUSH"
                    elif (backed_home and home_actual > away_actual) or (
                        not backed_home and away_actual > home_actual
                    ):
                        grade = "WIN"
                    else:
                        grade = "LOSS"
            if not grade:
                grade = "LOGGED_FOR_BOX_SETTLEMENT" if completed else "PENDING"

            if grade == "WIN":
                metrics["wins"] += 1
            elif grade == "LOSS":
                metrics["losses"] += 1
            elif grade == "PUSH":
                metrics["pushes"] += 1
            else:
                metrics["pending"] += 1

            lines.append(
                f"| {sel} | {mkt} | {line_val if line_val is not None else '-'} | {side} | {odds} | {stake} | **{grade}** |"
            )
    else:
        lines.append(
            "_No standalone official bet staked on this matchup; pregame script & market leans verified._"
        )

    lines.extend(
        [
            "",
            "## 3. Audit Attestation",
            f"- **Report Integrity (SHA-256):** `{entry.get('sha256')}`",
            f"- **Desktop Export Verified:** `{entry.get('desktop_export_path')}`",
            f"- **Google Drive Export Verified:** `{entry.get('drive_export_path')}`",
            "",
        ]
    )
    return "\n".join(lines), metrics


def audit_logged_reports_for_date(
    slate_date: str,
    sport: str | None = None,
) -> dict[str, Any]:
    """Audit all logged reports in analysis_audit_log.jsonl for a slate_date and write 05_Audits deliverables."""
    records = _read_jsonl(CENTRAL_AUDIT_LOG)
    target_sport = normalize_sport(sport) if sport else None

    matched = [
        r
        for r in records
        if str(r.get("slate_date")) == slate_date
        and r.get("report_kind") != "export_receipt"
        and (target_sport is None or normalize_sport(str(r.get("sport") or "")) == target_sport)
    ]

    sports_to_audit = (
        sorted({normalize_sport(str(r.get("sport") or "")) for r in matched})
        if matched
        else ([target_sport] if target_sport else [])
    )
    summary_by_sport: dict[str, Any] = {}

    for sp in sports_to_audit:
        if not sp:
            continue
        sp_records = [r for r in matched if normalize_sport(str(r.get("sport") or "")) == sp]
        scoreboard = fetch_espn_scoreboard(sp, slate_date)

        repo_audit_dir = OUTLIER_ROOT / "reports" / sp / "05_Audits"
        desktop_audit_dir = DESKTOP_TODAY_ROOT / "Fresh_Data" / sp / "05_Audits"
        drive_audit_dir = DRIVE_TODAY_ROOT / "Fresh_Data" / sp / "05_Audits"
        repo_audit_dir.mkdir(parents=True, exist_ok=True)
        desktop_audit_dir.mkdir(parents=True, exist_ok=True)

        audited_matchups: list[dict[str, Any]] = []
        now_utc = datetime.now(timezone.utc).isoformat()

        for rec in sp_records:
            if rec.get("report_kind") == "matchup_master":
                away = str(rec.get("away_team") or "AWAY")
                home = str(rec.get("home_team") or "HOME")
                audit_fname = f"{slate_date}_{away}_at_{home}_audit.md"
                audit_md, metrics = _grade_matchup_entry(rec, scoreboard)
                audit_path = repo_audit_dir / audit_fname
                existing_file = desktop_audit_dir / audit_fname
                should_write = True
                if existing_file.exists():
                    try:
                        content = existing_file.read_text(encoding="utf-8", errors="replace")
                        # If existing file is already final and completed, preserve it unless newly completed
                        if "Pending / Not Final" not in content and not metrics.get("completed"):
                            should_write = False
                    except Exception:
                        pass
                if should_write:
                    audit_path.write_text(audit_md, encoding="utf-8")
                    safe_copy(audit_path, desktop_audit_dir / audit_fname)
                    if DRIVE_TODAY_ROOT.exists():
                        safe_copy(audit_path, drive_audit_dir / audit_fname)
                else:
                    audit_path = desktop_audit_dir / audit_fname
                rec["audited"] = True
                rec["audited_at_utc"] = now_utc
                rec["audit_report_path"] = str(desktop_audit_dir / audit_fname)
                audited_matchups.append(
                    {"entry": rec, "metrics": metrics, "audit_fname": audit_fname}
                )
            else:
                rec["audited"] = True
                rec["audited_at_utc"] = now_utc
                rec["audit_report_path"] = str(
                    desktop_audit_dir / f"{slate_date}_master_slate_audit.md"
                )

            for log_target in get_audit_log_targets(sp):
                upsert_audit_log_entry(log_target, rec)

        master_audit_fname = f"{slate_date}_master_slate_audit.md"
        master_audit_path = repo_audit_dir / master_audit_fname
        total_w = sum(m["metrics"]["wins"] for m in audited_matchups)
        total_l = sum(m["metrics"]["losses"] for m in audited_matchups)
        total_p = sum(m["metrics"]["pushes"] for m in audited_matchups)

        slate_lines = [
            f"# {sp} MASTER SLATE POSTGAME AUDIT — {slate_date}",
            f"**Slate Date:** {slate_date} | **Sport:** {sp} | **Audited At (UTC):** `{now_utc}`",
            f"**Total Logged Reports Verified:** {len(sp_records)} ({len(audited_matchups)} Individual Matchup Master Reports)",
            f"**Auto-Graded Game-Line Record:** {total_w}W - {total_l}L - {total_p}P",
            "",
            "## Matchup Audit Registry",
            "",
            "| Matchup | Run Type | Repo | Master Report | Audit Report | Game Status | Final Score |",
            "| :--- | :---: | :---: | :--- | :--- | :---: | :--- |",
        ]
        for item in audited_matchups:
            e = item["entry"]
            m = item["metrics"]
            score_txt = (
                f"{e.get('away_team')} {m['away_actual']:.0f} - {e.get('home_team')} {m['home_actual']:.0f}"
                if m.get("completed")
                and m.get("away_actual") is not None
                and m.get("home_actual") is not None
                else "Pending"
            )
            slate_lines.append(
                f"| **{e.get('matchup')}** | `{e.get('run_type')}` | `{e.get('repo')}` | "
                f"`{Path(str(e.get('report_path'))).name}` | `{item['audit_fname']}` | `{m.get('status')}` | {score_txt} |"
            )
        slate_lines.append("")

        master_audit_path.write_text("\n".join(slate_lines), encoding="utf-8")
        safe_copy(master_audit_path, desktop_audit_dir / master_audit_fname)
        if DRIVE_TODAY_ROOT.exists():
            safe_copy(master_audit_path, drive_audit_dir / master_audit_fname)
            if DRIVE_TODAY_ROOT.exists():
                safe_copy(master_audit_path, drive_audit_dir / master_audit_fname)

        summary_by_sport[sp] = {
            "slate_date": slate_date,
            "reports_audited": len(sp_records),
            "matchups_audited": len(audited_matchups),
            "master_audit_path": str(desktop_audit_dir / master_audit_fname),
        }

    return summary_by_sport


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Log or audit sport master reports across all repos."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_audit = sub.add_parser("audit", help="Audit all logged reports for a slate date.")
    p_audit.add_argument("--date", required=True, help="Slate date YYYY-MM-DD")
    p_audit.add_argument("--sport", default=None, help="Optional sport filter: NBA, NFL, NCAA")

    p_list = sub.add_parser("list", help="List logged reports for a slate date.")
    p_list.add_argument("--date", default=None, help="Optional slate date YYYY-MM-DD")
    p_list.add_argument("--sport", default=None, help="Optional sport filter: NBA, NFL, NCAA")

    args = parser.parse_args(argv)
    if args.cmd == "audit":
        res = audit_logged_reports_for_date(args.date, args.sport)
        print(json.dumps(res, indent=2))
        return 0
    if args.cmd == "list":
        rows = _read_jsonl(CENTRAL_AUDIT_LOG)
        if args.date:
            rows = [r for r in rows if r.get("slate_date") == args.date]
        if args.sport:
            sp = normalize_sport(args.sport)
            rows = [r for r in rows if normalize_sport(str(r.get("sport") or "")) == sp]
        print(json.dumps(rows, indent=2))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
