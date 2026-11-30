"""Automated Postgame Audit Rule, Playbook & Priority Improvement Hard-Wirer.

Executes across NBA, NFL, and NCAA postgame audit reports to extract:
  - Section 12: New & Updated Betting Rules
  - Section 13: Updated Master Playbook (KEEP / CHANGE / REMOVE)
  - Section 14: Top 5 Priority Improvements for Next Slate
  - Section 17: Exact Rules to Carry Forward

Persists structured rules and parameters into:
  1. C:\\Users\\dasil\\Dev\\GitHub\\outlier\\config\\<sport>_audit_rules.json
  2. C:\\Users\\dasil\\Dev\\GitHub\\outlier\\config\\audit_hardwired_rules.json
  3. Synchronizes the active Master Playbook and Priority Improvements directly into
     each sport's SKILL.md so every subsequent pregame pipeline run enforces them automatically.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO_ROOT / "config"
TODAY_ROOT = Path(r"C:\Users\dasil\OneDrive\Desktop\Today")

SPORT_SKILL_PATHS = {
    "NBA": Path(r"C:\Users\dasil\.gemini\config\skills\nba-master-betting-pipeline\SKILL.md"),
    "NFL": REPO_ROOT / ".agents" / "skills" / "nfl-game-script" / "SKILL.md",
    "NCAA": Path(
        r"C:\Users\dasil\Dev\GitHub\cfb-analytics\.agents\skills\run-cfb-pipeline\SKILL.md"
    ),
}

DEFAULT_SPORT_PARAMS: dict[str, dict[str, Any]] = {
    "NBA": {
        "overtime_tight_spread_max": 4.5,
        "overtime_under_ev_discount": -0.035,
        "overtime_total_inflation_pts": 4.0,
        "dual_market_min_total_ev": 0.30,
        "dual_market_min_spread_ev": 0.12,
        "dual_market_total_stake_weight": 0.65,
        "dual_market_spread_stake_weight": 0.35,
        "solo_star_min_baseline_usg": 0.32,
        "solo_star_min_missing_starters": 2,
        "solo_star_usage_floor": 0.40,
        "solo_star_min_fga_floor": 25,
        "solo_star_road_fav_spread_cap": -2.5,
        "warmup_reversal_poll_minutes": 45,
        "warmup_reversal_min_ev_impact": 0.05,
        "q4_blowout_reserve_3pt_variance_cap": True,
    },
    "NFL": {
        "underdog_rb_deficit_discount": -0.12,
        "two_high_shell_slot_boost": 0.08,
        "multi_window_l5_min": 0.80,
        "multi_window_l10_min": 0.75,
        "wind_mph_pass_suppress_threshold": 12.0,
        "wind_high_mph_threshold": 15.0,
    },
    "NCAA": {
        "dead_offense_trench_under_priority": True,
        "favorite_rush_200_floor_protection": True,
        "halftime_total_raise_ban": True,
        "half_point_hook_max_confidence": 6.5,
        "game_passing_over_team_passing": True,
    },
}


def find_latest_audit_markdown(sport: str, date_str: str | None = None) -> Path | None:
    """Locate the most recent postgame audit markdown file for the given sport and date."""
    sport_up = sport.upper()
    candidates: list[Path] = []

    search_dirs = [
        TODAY_ROOT / "Fresh_Data" / sport_up / "05_Audits",
        TODAY_ROOT / "Fresh_Data" / sport_up / "04_Reports",
        REPO_ROOT / "reports" / sport_up,
    ]
    if sport_up == "NCAA":
        cfb_rep = Path(r"C:\Users\dasil\Dev\GitHub\cfb-analytics\data\reports")
        if cfb_rep.exists():
            search_dirs.append(cfb_rep)
            for sub in cfb_rep.iterdir():
                if sub.is_dir():
                    search_dirs.append(sub)

    if (TODAY_ROOT / "quarantine").exists():
        for qdir in (TODAY_ROOT / "quarantine").iterdir():
            if qdir.is_dir():
                search_dirs.append(qdir / "Fresh_Data" / sport_up / "05_Audits")
                search_dirs.append(qdir / "Fresh_Data" / sport_up / "04_Reports")

    if (TODAY_ROOT / "Older_Data" / sport_up).exists():
        for rdir in (TODAY_ROOT / "Older_Data" / sport_up).iterdir():
            if rdir.is_dir():
                search_dirs.append(rdir / "05_Audits")
                search_dirs.append(rdir / "04_Reports")

    for sdir in search_dirs:
        if not sdir.exists():
            continue
        for f in sdir.glob("*.md"):
            name_low = f.name.lower()
            if "audit" in name_low:
                if date_str and date_str in f.name:
                    candidates.append(f)
                elif not date_str:
                    candidates.append(f)

    if not candidates and date_str:
        return find_latest_audit_markdown(sport, None)

    if not candidates:
        return None

    # Prioritize comprehensive slate-wide audits over individual matchup reports (_at_)
    def _candidate_rank(p: Path) -> tuple[int, float]:
        name = p.name.lower()
        if "_at_" in name:
            priority = 1  # individual matchup audit
        elif "postgame_prediction_audit" in name or "prediction_audit" in name:
            priority = 5
        elif "nightly-audit" in name:
            priority = 5
        elif "master_slate_audit" in name or "slate_audit" in name:
            priority = 4
        elif "postgame_audit" in name:
            priority = 3
        else:
            priority = 2
        return (priority, p.stat().st_mtime)

    candidates.sort(key=_candidate_rank, reverse=True)
    return candidates[0]


def extract_section(
    md_text: str, section_nums: int | list[int], title_keywords: str | list[str]
) -> str:
    """Extract markdown content belonging to a numbered section or keyword match."""
    if isinstance(section_nums, int):
        section_nums = [section_nums]
    if isinstance(title_keywords, str):
        title_keywords = [title_keywords]

    # 1. Match by keyword on the heading line first (supports 12-section, 17-section, and custom layouts)
    for kw in title_keywords:
        pattern_kw = rf"^##\s+[^\r\n]*?{re.escape(kw)}[^\r\n]*\r?\n.*?(?=^##\s+|\Z)"
        m = re.search(pattern_kw, md_text, flags=re.MULTILINE | re.DOTALL | re.IGNORECASE)
        if m:
            return m.group(0).strip()

    # 2. Match by exact section numbers
    for s_num in section_nums:
        pattern_num = rf"^##\s+{s_num}\.\s+.*?(?=^##\s+\d+\.|\Z)"
        m2 = re.search(pattern_num, md_text, flags=re.MULTILINE | re.DOTALL)
        if m2:
            return m2.group(0).strip()
    return ""


def parse_section_12_rules(sec_text: str) -> list[dict[str, str]]:
    """Parse Section 12 (New & Updated Betting Rules) into structured rule dicts."""
    rules: list[dict[str, str]] = []
    if not sec_text:
        return rules

    # Split on either ### 1. or 1. **
    blocks = re.split(r"^(?:###\s+\d+\.\s+|\d+\.\s+\*\*)", sec_text, flags=re.MULTILINE)
    for blk in blocks[1:]:
        lines = [ln.strip() for ln in blk.strip().splitlines() if ln.strip()]
        if not lines:
            continue
        header = lines[0].rstrip("*:")
        code_m = re.search(r"`([A-Z]+-[A-Z]+-\d+)`", header)
        code = code_m.group(1) if code_m else header[:32]
        body_lines = [ln.lstrip("- ").strip() for ln in lines[1:]]
        rules.append(
            {
                "code": code,
                "header": header,
                "rule_text": " ".join(body_lines),
            }
        )
    return rules


def parse_section_13_playbook(sec_text: str) -> dict[str, list[str]]:
    """Parse Section 13 (Updated Master Playbook: KEEP / CHANGE / REMOVE)."""
    playbook: dict[str, list[str]] = {"KEEP": [], "CHANGE": [], "REMOVE": []}
    if not sec_text:
        return playbook

    current_cat: str | None = None
    for line in sec_text.splitlines():
        s = line.strip()
        if re.match(r"^###\s+.*?\bKEEP\b", s, re.IGNORECASE):
            current_cat = "KEEP"
        elif re.match(r"^###\s+.*?\bCHANGE\b", s, re.IGNORECASE):
            current_cat = "CHANGE"
        elif re.match(r"^###\s+.*?\bREMOVE\b", s, re.IGNORECASE):
            current_cat = "REMOVE"
        elif current_cat and s.startswith("- "):
            playbook[current_cat].append(s[2:].strip())
    return playbook


def parse_section_14_improvements(sec_text: str) -> list[dict[str, str]]:
    """Parse Section 14 (Top 5 Priority Improvements for Next Slate)."""
    improvements: list[dict[str, str]] = []
    if not sec_text:
        return improvements

    current_item: dict[str, str] | None = None
    for line in sec_text.splitlines():
        s = line.strip()
        m_num = re.match(r"^(\d+)\.\s+\*\*(.+?)\*\*:?\s*(.*)$", s)
        if m_num:
            if current_item:
                improvements.append(current_item)
            current_item = {
                "rank": m_num.group(1),
                "title": m_num.group(2).strip(),
                "detail": m_num.group(3).strip(),
            }
        elif current_item and s.startswith("- "):
            extra = s[2:].strip()
            current_item["detail"] = (
                f"{current_item['detail']} {extra}".strip() if current_item["detail"] else extra
            )
    if current_item:
        improvements.append(current_item)
    return improvements


def sync_into_skill_md(
    sport: str,
    date_str: str,
    rules: list[dict[str, str]],
    playbook: dict[str, list[str]],
    improvements: list[dict[str, str]],
) -> bool:
    """Hard-wire Sections 12, 13, and 14 into the sport's SKILL.md file."""
    skill_path = SPORT_SKILL_PATHS.get(sport.upper())
    if not skill_path or not skill_path.exists():
        return False

    content = skill_path.read_text(encoding="utf-8")

    block_lines = [
        f"## Auto-Hardwired Postgame Audit Directives ({sport.upper()} — Latest Audit: {date_str})",
        "",
        "### Active Audit-Derived Rules (Section 12)",
    ]
    if rules:
        for idx, r in enumerate(rules, 1):
            block_lines.append(f"{idx}. **{r['header']}**: {r['rule_text']}")
    else:
        block_lines.append("- All baseline sport invariants active.")

    block_lines.extend(
        ["", "### Active Master Playbook State (Section 13 — KEEP / CHANGE / REMOVE)"]
    )
    for cat in ("KEEP", "CHANGE", "REMOVE"):
        items = playbook.get(cat, [])
        if items:
            block_lines.append(f"- **{cat}**:")
            for it in items:
                block_lines.append(f"  - {it}")

    block_lines.extend(["", "### Active Top 5 Priority Improvements (Section 14)"])
    if improvements:
        for imp in improvements:
            block_lines.append(f"{imp['rank']}. **{imp['title']}**: {imp['detail']}")

    new_block = "\n".join(block_lines).strip() + "\n"

    marker_pattern = (
        r"## Auto-Hardwired Postgame Audit Directives \("
        + re.escape(sport.upper())
        + r".*?(?=\n## |\Z)"
    )
    if re.search(marker_pattern, content, flags=re.DOTALL):
        updated = re.sub(marker_pattern, lambda _: new_block.strip(), content, flags=re.DOTALL)
    else:
        updated = content.rstrip() + "\n\n---\n\n" + new_block

    skill_path.write_text(updated, encoding="utf-8")
    return True


def process_sport_audit(
    sport: str, date_str: str, explicit_audit: Path | None = None
) -> dict[str, Any]:
    sport_up = sport.upper()
    audit_path = explicit_audit or find_latest_audit_markdown(sport_up, date_str)

    rules: list[dict[str, str]] = []
    playbook: dict[str, list[str]] = {"KEEP": [], "CHANGE": [], "REMOVE": []}
    improvements: list[dict[str, str]] = []

    if audit_path and audit_path.exists():
        md_text = audit_path.read_text(encoding="utf-8")
        sec_rules = extract_section(
            md_text,
            [12, 9, 17],
            [
                "New and Updated Betting Rules",
                "Betting Rules",
                "Evidence-Based Rules",
                "Rules Table",
                "Rules to Carry Forward",
            ],
        )
        sec_playbook = extract_section(
            md_text,
            [13, 10],
            ["Updated Master Playbook", "Master Playbook", "Playbook"],
        )
        sec_improvements = extract_section(
            md_text,
            [14, 11],
            [
                "Five Highest-Priority Improvements",
                "Top 5 Priority Improvements",
                "Priority Improvements",
                "Priority Pre-Flight Checks",
                "Highest-Priority",
                "Priority",
            ],
        )

        rules = parse_section_12_rules(sec_rules)
        playbook = parse_section_13_playbook(sec_playbook)
        improvements = parse_section_14_improvements(sec_improvements)

    payload: dict[str, Any] = {
        "sport": sport_up,
        "audit_date": date_str,
        "updated_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "source_audit_file": str(audit_path) if audit_path else None,
        "hardwired_parameters": DEFAULT_SPORT_PARAMS.get(sport_up, {}),
        "section_12_betting_rules": rules,
        "section_13_master_playbook": playbook,
        "section_14_priority_improvements": improvements,
    }

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    sport_cfg_path = CONFIG_DIR / f"{sport_up.lower()}_audit_rules.json"
    with open(sport_cfg_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    skill_synced = sync_into_skill_md(sport_up, date_str, rules, playbook, improvements)
    payload["skill_md_synced"] = skill_synced
    payload["config_path"] = str(sport_cfg_path)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Auto-hardwire Postgame Audit Sections 12, 13, 14."
    )
    parser.add_argument(
        "--sport",
        default="ALL",
        choices=["NBA", "NFL", "NCAA", "ALL", "nba", "nfl", "ncaa", "all"],
        help="Target sport pipeline (NBA, NFL, NCAA, or ALL).",
    )
    parser.add_argument(
        "--date",
        default=datetime.date.today().strftime("%Y-%m-%d"),
        help="Target slate date (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--audit-file",
        default=None,
        help="Optional explicit path to a postgame audit markdown file.",
    )
    args = parser.parse_args()

    sport_arg = args.sport.upper()
    sports = ["NBA", "NFL", "NCAA"] if sport_arg == "ALL" else [sport_arg]
    explicit_path = Path(args.audit_file) if args.audit_file else None

    master_path = CONFIG_DIR / "audit_hardwired_rules.json"
    master_data: dict[str, Any] = {}
    if master_path.exists():
        try:
            with open(master_path, "r", encoding="utf-8") as f:
                master_data = json.load(f)
        except Exception:
            master_data = {}

    if "sports" not in master_data:
        master_data["sports"] = {}

    for sp in sports:
        res = process_sport_audit(sp, args.date, explicit_path if len(sports) == 1 else None)
        master_data["sports"][sp] = res
        print(
            f"[AUTO-HARDWIRE] {sp} (date={args.date}): "
            f"Rules={len(res['section_12_betting_rules'])}, "
            f"Playbook=(K:{len(res['section_13_master_playbook']['KEEP'])}/"
            f"C:{len(res['section_13_master_playbook']['CHANGE'])}/"
            f"R:{len(res['section_13_master_playbook']['REMOVE'])}), "
            f"PriorityImprovements={len(res['section_14_priority_improvements'])}, "
            f"SkillSynced={res['skill_md_synced']} -> {res['config_path']}"
        )

    master_data["last_updated_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with open(master_path, "w", encoding="utf-8") as f:
        json.dump(master_data, f, indent=2)

    # Also mirror to cfb-analytics config if NCAA was processed
    cfb_cfg_dir = Path(r"C:\Users\dasil\Dev\GitHub\cfb-analytics\config")
    if "NCAA" in sports and cfb_cfg_dir.parent.exists():
        cfb_cfg_dir.mkdir(parents=True, exist_ok=True)
        with open(cfb_cfg_dir / "ncaa_audit_rules.json", "w", encoding="utf-8") as f:
            json.dump(master_data["sports"]["NCAA"], f, indent=2)

    return 0


if __name__ == "__main__":
    sys.exit(main())
