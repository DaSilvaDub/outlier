"""Automatic NBA injury-diff watcher, slate re-run trigger, and Under escalation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from outlier_nba.identity import name_key
from outlier_nba.ingest.espn_slate import InjuryNote

_SCRATCH_STATUSES = ("out", "doubtful", "dnp")


@dataclass(frozen=True)
class InjuryTrigger:
    """A material new scratch or availability downgrade detected against the last snapshot."""

    team: str
    player: str
    prev_status: str
    new_status: str
    proj_min: float
    proj_pts: float
    priority: int | None
    reason: str


@dataclass(frozen=True)
class UnderEscalation:
    """High-priority Under callout emitted when a material scratch lowers a game's total."""

    game: str
    team: str
    scratched_players: tuple[str, ...]
    old_total: float | None
    new_total: float
    live_total: float | None
    model_drop: float | None
    market_edge_pts: float | None
    recommendation: str


@dataclass(frozen=True)
class WatchResult:
    """Outcome of a single injury-watch poll."""

    day: str
    triggered: bool
    triggers: tuple[InjuryTrigger, ...]
    escalations: tuple[UnderEscalation, ...]
    refreshed_report: str | None = None
    refreshed_json: str | None = None
    toast_sent: bool = False
    note: str = ""


def _is_scratch(status: str) -> bool:
    low = (status or "").strip().lower()
    return any(tok in low for tok in _SCRATCH_STATUSES)


def find_latest_master_json(reports_dir: Path, day: str) -> Path | None:
    """Return the newest ``nba_master_<day>_*.json`` in ``reports_dir`` if present."""
    if not reports_dir.is_dir():
        return None
    matches = sorted(
        reports_dir.glob(f"nba_master_{day}_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return matches[0] if matches else None


def snapshot_injuries(master_data: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """Map ``(team, name_key)`` -> injury status from a saved ``nba_master`` payload."""
    out: dict[tuple[str, str], str] = {}
    for row in master_data.get("board") or ():
        home = str(row.get("home") or "")
        away = str(row.get("away") or "")
        for team, key in ((home, "injuries_home"), (away, "injuries_away")):
            for note in row.get(key) or ():
                player = str(note.get("player") or "").strip()
                if team and player:
                    out[(team, name_key(player))] = str(note.get("status") or "")
    return out


def _row_proj_pts(row: Mapping[str, Any]) -> float | None:
    """Projected points for one ``player_projections`` row, whatever shape it carries.

    ``outlier_nba.player_model.project`` writes points under ``stats["PTS"]["mean"]``; the
    flat ``pts_mean`` / ``pts`` spellings are older payloads. Reading only the flat ones left
    every projection at 0.0, so the points leg of the materiality test never fired.
    """
    pts_val = row.get("pts_mean")
    if pts_val is None and isinstance(row.get("pts"), Sequence):
        pts_val = row["pts"][0]
    if pts_val is None:
        stats = row.get("stats")
        if isinstance(stats, Mapping):
            pts = stats.get("PTS")
            if isinstance(pts, Mapping):
                pts_val = pts.get("mean")
            elif pts is not None:
                pts_val = pts
    try:
        return float(pts_val) if pts_val is not None else None
    except (TypeError, ValueError):
        return None


def player_projection_map(
    master_data: Mapping[str, Any],
) -> dict[tuple[str, str], dict[str, float]]:
    """Map ``(team, name_key)`` -> projected minutes/points from ``player_projections``."""
    out: dict[tuple[str, str], dict[str, float]] = {}
    pp = master_data.get("player_projections") or {}
    for row in pp.get("rows") or ():
        team = str(row.get("team") or "")
        player = str(row.get("player") or "").strip()
        if not (team and player):
            continue
        pts_val = _row_proj_pts(row)
        out[(team, name_key(player))] = {
            "min": float(row.get("minutes") or 0.0),
            "pts": float(pts_val or 0.0),
        }
    return out


def detect_material_scratches(
    prev_master: Mapping[str, Any],
    current_injuries: Mapping[str, Sequence[InjuryNote]],
    *,
    min_minutes: float = 20.0,
    min_pts: float = 12.0,
    max_priority: int = 2,
    already_seen: Mapping[str, str] | None = None,
) -> list[InjuryTrigger]:
    """Return newly scratched high-impact players on today's slate.

    A player triggers a refresh when:
    - their team is on ``prev_master``'s board (and not yet started),
    - their live status is Out / Doubtful / DNP,
    - they were NOT already Out / Doubtful / DNP in ``prev_master`` (or ``already_seen``), and
    - they are material (``proj_min >= min_minutes``, ``proj_pts >= min_pts``, or
      ``priority <= max_priority``).
    """
    prev_inj = snapshot_injuries(prev_master)
    proj_map = player_projection_map(prev_master)
    seen = already_seen or {}

    active_teams: set[str] = set()
    for row in prev_master.get("board") or ():
        if not row.get("started"):
            if row.get("home"):
                active_teams.add(str(row["home"]))
            if row.get("away"):
                active_teams.add(str(row["away"]))

    triggers: list[InjuryTrigger] = []
    for team in sorted(active_teams):
        for note in current_injuries.get(team, ()):
            if not _is_scratch(note.status):
                continue
            player_key = name_key(note.player)
            key = (team, player_key)
            seen_key = f"{team}:{player_key}"
            prev_status = seen.get(seen_key) or prev_inj.get(key, "Active/Unlisted")
            if _is_scratch(prev_status):
                continue
            proj = proj_map.get(key, {})
            p_min = float(proj.get("min", 0.0))
            p_pts = float(proj.get("pts", 0.0))
            is_material = (
                p_min >= min_minutes
                or p_pts >= min_pts
                or (note.priority is not None and note.priority <= max_priority)
            )
            if not is_material:
                continue
            reasons = []
            if p_min >= min_minutes:
                reasons.append(f"{p_min:.1f} proj min")
            if p_pts >= min_pts:
                reasons.append(f"{p_pts:.1f} proj pts")
            if note.priority is not None and note.priority <= max_priority:
                reasons.append(f"priority {note.priority}")
            triggers.append(
                InjuryTrigger(
                    team=team,
                    player=note.player,
                    prev_status=prev_status,
                    new_status=note.status,
                    proj_min=p_min,
                    proj_pts=p_pts,
                    priority=note.priority,
                    reason=", ".join(reasons),
                )
            )
    return triggers


def evaluate_under_escalations(
    prev_master: Mapping[str, Any],
    new_master: Mapping[str, Any],
    triggers: Sequence[InjuryTrigger],
    *,
    min_market_edge_pts: float = 2.0,
) -> list[UnderEscalation]:
    """Identify games where a material scratch makes the Under a high-priority alert."""
    triggers_by_team: dict[str, list[InjuryTrigger]] = {}
    for t in triggers:
        triggers_by_team.setdefault(t.team, []).append(t)

    prev_games = {
        f"{g.get('away')}@{g.get('home')}": g for g in (prev_master.get("board") or ())
    }
    escalations: list[UnderEscalation] = []
    for g in new_master.get("board") or ():
        away = str(g.get("away") or "")
        home = str(g.get("home") or "")
        matchup = f"{away}@{home}"
        game_triggers = [*triggers_by_team.get(away, ()), *triggers_by_team.get(home, ())]
        if not game_triggers:
            continue
        prev_g = prev_games.get(matchup, {})
        prior = prev_g.get("total_mean")
        new_tot = float(g.get("total_mean") or 0.0)
        live_tot = None
        if isinstance(g.get("lines"), Mapping) and g["lines"].get("tot_line") is not None:
            live_tot = float(g["lines"]["tot_line"])
        if prior is None:
            old_total = None
            model_drop = None
        else:
            old_total = round(float(prior), 1)
            model_drop = round(new_tot - float(prior), 1)
        market_edge = round(live_tot - new_tot, 1) if live_tot is not None else None
        # Escalate if the new model total sits >= min_market_edge_pts below the live book total,
        # OR if a high-usage scorer (>= 12 proj pts) scratched and the model total dropped.
        # A missing prior total is unknown, so the drop branch does not run.
        high_usage_scratch = any(t.proj_pts >= 12.0 or t.proj_min >= 20.0 for t in game_triggers)
        if (market_edge is not None and market_edge >= min_market_edge_pts) or (
            high_usage_scratch and model_drop is not None and model_drop <= -0.5
        ):
            scratched_names = tuple(
                _scratch_label(t.player, t.team, t.new_status) for t in game_triggers
            )
            if live_tot is not None and market_edge is not None and market_edge >= min_market_edge_pts:
                rec = f"HIGH-PRIORITY UNDER {live_tot:g} (model {new_tot:.1f}, edge {market_edge:+.1f} pts)"
            else:
                assert model_drop is not None
                rec = f"HIGH-PRIORITY UNDER LEAN — downgrade {matchup} total/team total ({model_drop:+.1f} pts)"
            escalations.append(
                UnderEscalation(
                    game=matchup,
                    team=game_triggers[0].team,
                    scratched_players=scratched_names,
                    old_total=old_total,
                    new_total=round(new_tot, 1),
                    live_total=live_tot,
                    model_drop=model_drop,
                    market_edge_pts=market_edge,
                    recommendation=rec,
                )
            )
    return escalations


def _scratch_label(player: str, team: str, status: str) -> str:
    return f"{player} ({team}, {status})"


def _alert_rows(
    triggers: Sequence[InjuryTrigger], escalations: Sequence[UnderEscalation]
) -> tuple[dict[str, Any], ...]:
    recs = {
        label: esc.recommendation for esc in escalations for label in esc.scratched_players
    }
    rows: list[dict[str, Any]] = []
    for trig in triggers:
        row = asdict(trig)
        rec = recs.get(_scratch_label(trig.player, trig.team, trig.new_status))
        if rec:
            row["recommendation"] = rec
        rows.append(row)
    return tuple(rows)


def _lock_held_by_live_pid(lock_path: Path) -> bool:
    """Ignore a lock whose pid is gone. A killed run must not block the rest of the day."""
    if not lock_path.is_file():
        return False
    try:
        pid = int(lock_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    from outlier_scrapers.desk_snapshot import _pid_is_running

    return _pid_is_running(pid)


def send_windows_toast(title: str, body: str) -> bool:
    """Display a native Windows 10/11 Toast popup notification. Returns True on success."""
    if sys.platform != "win32":
        return False
    safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    safe_body = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    ps_script = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml(@"
<toast>
  <visual>
    <binding template="ToastGeneric">
      <text>{safe_title}</text>
      <text>{safe_body}</text>
    </binding>
  </visual>
</toast>
"@)
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Outlier NBA Pipeline").Show($toast)
"""
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def _load_seen(state_path: Path) -> dict[str, str]:
    if not state_path.is_file():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_seen(state_path: Path, seen: Mapping[str, str]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(dict(seen), f, indent=1, sort_keys=True)


def run_injury_watch(
    day: str,
    *,
    reports_dir: Path,
    fetch_injuries_fn: Callable[[], Mapping[str, Sequence[InjuryNote]]],
    refresh_slate_fn: Callable[[tuple[dict[str, Any], ...]], tuple[Path, Path]],
    toast_fn: Callable[[str, str], bool] = send_windows_toast,
    enable_toast: bool = True,
) -> WatchResult:
    """Check for material new scratches, trigger a slate refresh, and send a Toast alert."""
    latest_json = find_latest_master_json(reports_dir, day)
    if latest_json is None:
        return WatchResult(
            day=day,
            triggered=False,
            triggers=(),
            escalations=(),
            note=f"No baseline nba_master_{day}_*.json found in {reports_dir}",
        )

    with open(latest_json, "r", encoding="utf-8") as f:
        prev_master = json.load(f)

    state_path = reports_dir / f"injury_watch_seen_{day}.json"
    lock_path = reports_dir / f"injury_watch_{day}.lock"
    if _lock_held_by_live_pid(lock_path):
        return WatchResult(
            day=day,
            triggered=False,
            triggers=(),
            escalations=(),
            note="Injury watch refresh already in progress",
        )

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(str(os.getpid()), encoding="utf-8")
    try:
        seen = _load_seen(state_path)
        current_injuries = fetch_injuries_fn()
        triggers = detect_material_scratches(
            prev_master,
            current_injuries,
            already_seen=seen,
        )
        if not triggers:
            return WatchResult(
                day=day,
                triggered=False,
                triggers=(),
                escalations=(),
                note="No material new scratches detected",
            )

        # Totals come from the refresh. Write the report after escalation so the
        # high-priority heading is used only when a recommendation exists.
        refreshed_md, refreshed_js = refresh_slate_fn(())
        with open(refreshed_js, "r", encoding="utf-8") as f:
            new_master = json.load(f)

        escalations = evaluate_under_escalations(prev_master, new_master, triggers)
        alerts = _alert_rows(triggers, escalations)
        if any(row.get("recommendation") for row in alerts):
            refreshed_md, refreshed_js = refresh_slate_fn(alerts)

        for t in triggers:
            seen[f"{t.team}:{name_key(t.player)}"] = t.new_status
        _save_seen(state_path, seen)

        toast_sent = False
        if enable_toast:
            names = ", ".join(f"{t.player} ({t.team} {t.new_status})" for t in triggers[:3])
            if escalations:
                title = f"HIGH-PRIORITY UNDER: {escalations[0].game}"
                body = f"Scratch: {names} | {escalations[0].recommendation}"
            else:
                title = f"NBA Injury Refresh ({day})"
                body = f"Material scratch: {names}. Slate & projections refreshed."
            toast_sent = toast_fn(title, body)

        return WatchResult(
            day=day,
            triggered=True,
            triggers=tuple(triggers),
            escalations=tuple(escalations),
            refreshed_report=str(refreshed_md),
            refreshed_json=str(refreshed_js),
            toast_sent=toast_sent,
            note=f"Refreshed slate on {len(triggers)} material scratch(es)",
        )
    finally:
        if lock_path.exists():
            lock_path.unlink(missing_ok=True)
