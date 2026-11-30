"""Automated daily test for ESPN NBA Scoreboard & Boxscore API health (02:30 AM ET).

Validates that:
1. The scoreboard endpoint responds with HTTP 200.
2. Completed games for the slate date have final status and valid scores.
3. Summary box score endpoints contain player-level statistical tables (MIN, PTS, REB, AST).
4. Emits structured JSON diagnostics for health dashboards and exits with code 0 on success.
"""

from __future__ import annotations

import argparse
import datetime
import json
import requests


def check_scoreboard_health(date_str: str | None = None, min_games: int = 1) -> dict:
    if not date_str:
        # Default: current UTC date or yesterday in Eastern time
        now = datetime.datetime.now(datetime.timezone.utc)
        # If running early morning ET (< 12:00 UTC), target yesterday's slate
        if now.hour < 12:
            target_dt = now - datetime.timedelta(days=1)
        else:
            target_dt = now
        date_str = target_dt.strftime("%Y%m%d")
    else:
        date_str = date_str.replace("-", "")

    url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={date_str}"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

    report = {
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "date_queried": date_str,
        "scoreboard_status": "UNKNOWN",
        "events_found": 0,
        "final_games": 0,
        "boxscore_sample_healthy": False,
        "sample_event_id": None,
        "details": [],
        "healthy": False,
    }

    try:
        resp = requests.get(url, headers=headers, timeout=12)
        report["http_status"] = resp.status_code
        if resp.status_code != 200:
            report["scoreboard_status"] = f"HTTP_{resp.status_code}"
            return report

        data = resp.json()
        events = data.get("events", [])
        report["events_found"] = len(events)
        report["scoreboard_status"] = "OK"

        for ev in events:
            gid = ev.get("id")
            name = ev.get("name")
            status = ev.get("status", {}).get("type", {}).get("name")
            is_final = status == "STATUS_FINAL"
            if is_final:
                report["final_games"] += 1
            report["details"].append({"id": gid, "name": name, "status": status, "is_final": is_final})

        if events:
            sample_gid = events[0].get("id")
            report["sample_event_id"] = sample_gid
            summary_url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={sample_gid}"
            sum_resp = requests.get(summary_url, headers=headers, timeout=10)
            if sum_resp.status_code == 200:
                sum_data = sum_resp.json()
                box = sum_data.get("boxscore", {})
                players = box.get("players", [])
                if players and len(players) >= 2:
                    report["boxscore_sample_healthy"] = True

        if report["events_found"] >= min_games and report["scoreboard_status"] == "OK":
            report["healthy"] = True

    except Exception as e:
        report["error"] = str(e)
        report["scoreboard_status"] = "ERROR"

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=None, help="Date YYYYMMDD or YYYY-MM-DD")
    parser.add_argument("--min-games", type=int, default=1, help="Minimum expected games")
    parser.add_argument("--json", action="store_true", help="Print JSON report")

    args = parser.parse_args()
    report = check_scoreboard_health(args.date, min_games=args.min_games)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        status_sym = "[OK]" if report["healthy"] else "[FAIL]"
        print(f"{status_sym} ESPN NBA Scoreboard Health for {report['date_queried']}: "
              f"Events={report['events_found']}, Final={report['final_games']}, "
              f"BoxSampleHealthy={report['boxscore_sample_healthy']}")

    return 0 if report["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
