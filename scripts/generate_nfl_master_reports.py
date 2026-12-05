#!/usr/bin/env python3
"""CLI to generate NFL Master Daily Slate Report & Individual Matchup Master Reports.

Usage:
    python scripts/generate_nfl_master_reports.py --date 2026-11-09
    python scripts/generate_nfl_master_reports.py --date 2026-11-09 --away BUF --home MIN --run-type single_matchup
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from outlier_nfl.constants import resolve_reports_dir  # noqa: E402
from outlier_nfl.master_reports import generate_nfl_master_reports_for_date  # noqa: E402
from outlier_nfl.utils import to_eastern_datetime  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate NFL Master Daily & Matchup Master Reports.")
    parser.add_argument("--date", default=None, help="Slate date YYYY-MM-DD (default: today US Eastern).")
    parser.add_argument("--away", default=None, help="Optional away team filter for single-matchup run.")
    parser.add_argument("--home", default=None, help="Optional home team filter for single-matchup run.")
    parser.add_argument("--run-type", default="manual", choices=["scheduled", "manual", "single_matchup"])
    parser.add_argument("--normalized-dir", type=Path, default=REPO_ROOT / "data" / "NFL" / "normalized")
    parser.add_argument("--reports-dir", type=Path, default=resolve_reports_dir(REPO_ROOT / "reports" / "NFL"))
    args = parser.parse_args(argv)

    now_et = to_eastern_datetime(datetime.now(timezone.utc))
    slate_date = args.date or (now_et.date().isoformat() if now_et else datetime.now(timezone.utc).date().isoformat())

    matchup_filter = None
    run_type = args.run_type
    if args.away and args.home:
        matchup_filter = (args.away.strip().upper(), args.home.strip().upper())
        if run_type == "manual":
            run_type = "single_matchup"

    generate_nfl_master_reports_for_date(
        slate_date,
        normalized_dir=args.normalized_dir,
        reports_dir=args.reports_dir,
        run_type=run_type,
        matchup_filter=matchup_filter,
        export_to_fresh_data=True,
        print_summary=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
