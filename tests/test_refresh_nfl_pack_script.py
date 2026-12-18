"""Behavior of scripts/refresh_nfl_pack.ps1: empty slates and sport-scoped holds.

Drives the real script with pwsh. ESPN, the pipeline, and the export are a
Python stub so the test never touches the network or the canonical checkout.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
REFRESH = REPO_ROOT / "scripts" / "refresh_nfl_pack.ps1"
KEPT_PACK = "player,team\nKeeper,BUF\n"
HEADER_ONLY = "player,team\n"
ONE_ROW = "player,team\nNew Player,KC\n"

_STUB = r"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["NFL_STUB_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\n")


if args and args[0] == "-c" and "scoreboard" in args[1]:
    counts = json.loads(os.environ.get("NFL_GAME_COUNTS") or "{}")
    print(counts.get(args[-1], 0))
    raise SystemExit(0)

if "-m" in args and "outlier_nfl.pipeline" in args:
    date = args[args.index("--date") + 1]
    dest = Path(os.environ["OUTLIER_SCHEDULED_REPO_ROOT"]) / "data/NFL/normalized" / f"summary_{date}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(
        json.dumps({"events_count": int(os.environ.get("NFL_EVENTS_COUNT", "0"))}) + "\n",
        encoding="utf-8",
    )
    raise SystemExit(0)

if any("export_nfl_extra_pack.py" in arg for arg in args):
    out = Path(args[args.index("--out") + 1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(os.environ["NFL_EXPORT_CSV"], encoding="utf-8", newline="")
    raise SystemExit(0)

raise SystemExit(0)
"""


def _eastern_today():
    return datetime.now(ZoneInfo("America/New_York")).date()


def _pwsh():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell is None:
        pytest.skip("PowerShell unavailable")
    return shell


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ps_hashtable(args: list[str]) -> str:
    """Named splat. An array splat binds by position, so -DriveRoot would become -Date."""
    parts: list[str] = []
    index = 0
    while index < len(args):
        name = args[index].lstrip("-")
        if index + 1 < len(args) and not args[index + 1].startswith("-"):
            parts.append(f"{name} = {_ps_quote(args[index + 1])}")
            index += 2
        else:
            parts.append(f"{name} = $true")
            index += 1
    return "; ".join(parts)


def _run(
    tmp_path: Path,
    script_args: list[str],
    *,
    game_counts: dict[str, int] | None = None,
    export_csv: str = HEADER_ONLY,
    events_count: int = 0,
    hold: dict | None = None,
    summary_date: str | None = None,
    summary_events: int = 0,
):
    shell = _pwsh()
    fake_c = tmp_path / "c"
    repo = fake_c / "Users" / "dasil" / "Dev" / "GitHub" / "outlier"
    # Windows already has a C: drive. Redirect fixed paths only in sandbox
    # copies, including the fallback hold files outside the repository.
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    for name in (REFRESH.name, "publication_guards.ps1"):
        source = (REFRESH.parent / name).read_text(encoding="utf-8")
        sandboxed = source.replace("C:\\Users\\dasil", str(fake_c / "Users" / "dasil"))
        (scripts / name).write_text(sandboxed, encoding="utf-8")
    (scripts / "organize_desktop_today.py").touch()
    (repo / "data" / "NFL" / "normalized").mkdir(parents=True)
    (repo / "data" / "NFL" / "exports").mkdir(parents=True)
    if hold is not None:
        hold_path = repo / "docs" / "remediation" / "publication_hold.json"
        hold_path.parent.mkdir(parents=True)
        hold_path.write_text(json.dumps(hold), encoding="utf-8")
    if summary_date is not None:
        summary = repo / "data" / "NFL" / "normalized" / f"summary_{summary_date}.json"
        summary.write_text(json.dumps({"events_count": summary_events}), encoding="utf-8")

    drive = tmp_path / "drive"
    rolling = drive / "today" / "extra_packs" / "nfl_only.csv"
    rolling.parent.mkdir(parents=True)
    rolling.write_text(KEPT_PACK, encoding="utf-8")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "stub.py"
    stub.write_text(_STUB, encoding="utf-8")
    stub.chmod(0o755)
    log = tmp_path / "stub.log"
    log.write_text("", encoding="utf-8")

    bound = _ps_hashtable(["-DriveRoot", str(drive), *script_args])
    harness = tmp_path / "harness.ps1"
    harness.write_text(
        "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                f"$env:OUTLIER_SCHEDULED_REPO_ROOT = {_ps_quote(str(repo))}",
                f"$env:OUTLIER_NFL_REPORTS_DIR = {_ps_quote(str(repo / 'reports'))}",
                f"function python {{ & {_ps_quote(sys.executable)} {_ps_quote(str(stub))} @args }}",
                f"$env:NFL_STUB_LOG = {_ps_quote(str(log))}",
                f"$env:NFL_GAME_COUNTS = {_ps_quote(json.dumps(game_counts or {}))}",
                "$env:NFL_EXPORT_CSV = @'",
                export_csv,
                "'@",
                f"$env:NFL_EVENTS_COUNT = {_ps_quote(str(events_count))}",
                "try {",
                f"  $refreshArgs = @{{ {bound} }}",
                f"  & {_ps_quote(str(scripts / REFRESH.name))} @refreshArgs",
                "  $code = $LASTEXITCODE",
                "} catch {",
                '  Write-Output ("CAUGHT=" + $_.Exception.Message)',
                "  exit 1",
                "}",
                "if ($null -eq $code) { $code = 0 }",
                "exit $code",
                "",
            ]
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-File", str(harness)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"},
    )
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    return result, rolling.read_text(encoding="utf-8"), calls, drive


def test_zero_game_day_does_not_advance_onto_another_empty_date_or_publish(tmp_path):
    today = _eastern_today()
    nxt = today + timedelta(days=1)
    counts = {today.strftime("%Y%m%d"): 0, nxt.strftime("%Y%m%d"): 0}
    result, rolling, calls, drive = _run(tmp_path, [], game_counts=counts, events_count=0)

    output = result.stdout + result.stderr
    assert result.returncode == 4, output
    assert "NFL-NO-SLATE" in output
    assert "falling back to next day's slate" not in output
    assert "Published nfl_only.csv" not in output
    assert rolling == KEPT_PACK
    assert not (drive / "today" / f"extra_packs_{nxt.isoformat()}_latest").exists()
    scoreboard = [call for call in calls if call and call[0] == "-c" and "scoreboard" in call[1]]
    assert [call[-1] for call in scoreboard] == [today.strftime("%Y%m%d"), nxt.strftime("%Y%m%d")]
    assert not any("outlier_nfl.pipeline" in call for call in calls)


def test_explicit_empty_events_do_not_publish_a_header_only_csv(tmp_path):
    slate = "2026-12-16"
    result, rolling, calls, _drive = _run(
        tmp_path,
        ["-Date", slate, "-SkipPipeline"],
        summary_date=slate,
        summary_events=0,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 4, output
    assert "NFL-NO-SLATE" in output
    assert "Published nfl_only.csv" not in output
    assert rolling == KEPT_PACK
    assert not any("organize_desktop_today.py" in arg for call in calls for arg in call)


def test_missing_summary_does_not_publish_a_header_only_csv(tmp_path):
    result, rolling, calls, _drive = _run(tmp_path, ["-Date", "2026-12-16", "-SkipPipeline"])
    assert result.returncode == 2, result.stdout + result.stderr
    assert rolling == KEPT_PACK
    assert not any("organize_desktop_today.py" in arg for call in calls for arg in call)


def test_next_day_with_games_still_publishes_that_slate(tmp_path):
    today = _eastern_today()
    nxt = today + timedelta(days=1)
    counts = {today.strftime("%Y%m%d"): 0, nxt.strftime("%Y%m%d"): 4}
    result, rolling, calls, _drive = _run(
        tmp_path,
        [],
        game_counts=counts,
        export_csv=ONE_ROW,
        events_count=4,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert f"falling back to next day's slate ({nxt.isoformat()})" in output
    assert rolling == ONE_ROW
    assert any(
        call[call.index("--date") + 1] == nxt.isoformat()
        for call in calls
        if "outlier_nfl.pipeline" in call
    )


def test_nba_only_hold_does_not_abort_the_nfl_drive_copy(tmp_path):
    result, rolling, _calls, _drive = _run(
        tmp_path,
        ["-Date", "2026-12-20", "-SkipPipeline"],
        export_csv=ONE_ROW,
        hold={"active": True, "sports": ["NBA"]},
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Publication hold active" not in output
    assert "Published nfl_only.csv" in output
    assert rolling == ONE_ROW


@pytest.mark.parametrize(
    "hold",
    [
        {"active": True, "sports": ["NFL"]},
        {"active": True, "sports": ["nfl"]},
        {"active": True},
        {"active": True, "sports": []},
    ],
)
def test_hold_that_names_nfl_or_no_sport_blocks_the_drive_copy(tmp_path, hold):
    result, rolling, _calls, _drive = _run(
        tmp_path,
        ["-Date", "2026-12-20", "-SkipPipeline"],
        export_csv=ONE_ROW,
        hold=hold,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "Published nfl_only.csv" not in output
    assert rolling == KEPT_PACK


def test_inactive_hold_still_publishes(tmp_path):
    result, rolling, _calls, _drive = _run(
        tmp_path,
        ["-Date", "2026-12-20", "-SkipPipeline"],
        export_csv=ONE_ROW,
        hold={"active": False, "sports": ["NFL"]},
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert rolling == ONE_ROW
