---
name: daily-sports-pack-refresh
description: >-
  Standardized multi-sport runbook and automation matrix for daily pack refreshes
  across NFL, NBA, and NCAA (CFB). Covers runner script interfaces, Windows Task Scheduler
  automations, Google Drive publishing, Desktop Today organization, and automated AWS Cognito
  session token self-healing on HTTP 403.
---

# Daily Sports Pack Refresh & Automation Runbook

Use this skill when executing intraday pack refreshes, troubleshooting scheduled tasks (`Sports_*_Pack_Refresh_*`), or resolving Outlier API authentication expiration across **NFL**, **NBA**, and **NCAA**.

---

## 1. Two-Tier Pack Refresh Architecture

All three sports implement a standardized two-tier architecture:

```
[Windows Scheduled Task / User CLI]
                 │
                 ▼
   scripts/run_<sport>_pack_refresh.ps1     <-- Standard Runner (checks $LASTEXITCODE, runs organizer)
                 │
                 ▼
   scripts/refresh_<sport>_pack.ps1         <-- Core Logic (pipeline, extra pack CSV, injury filter, Drive publish)
                 │
                 ▼
   scripts/organize_desktop_today.py        <-- Desktop Today Organizer (--sport <SPORT>)
```

### Script Matrix

| Sport | Core Pack Refresh Script | Task Runner Script | Extra Pack Output | Drive Destination | Desktop Today Subdirs |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **NFL** | `scripts/refresh_nfl_pack.ps1` | `scripts/run_nfl_pack_refresh.ps1` | `data/NFL/exports/nfl_only.csv` | `today/extra_packs/nfl_only.csv` | `Today/Fresh_Data/NFL/` |
| **NBA** | `scripts/refresh_nba_pack.ps1` | `scripts/run_nba_pack_refresh.ps1` | `data/NBA/exports/nba_only.csv` | `today/extra_packs/nba_only.csv` | `Today/Fresh_Data/NBA/` |
| **NCAA** | `scripts/refresh_ncaa_pack.ps1` | `scripts/run_ncaa_pack_refresh.ps1` | `data/NCAAFB/exports/ncaafb_only.csv` | `today/extra_packs/ncaafb_only.csv` | `Today/Fresh_Data/NCAA/` |

---

## 2. Standardized Script Interfaces

### A. Task Runner Scripts (`run_<sport>_pack_refresh.ps1`)
All runner scripts accept identical parameters:
```powershell
param(
    [string]$Date = "",
    [switch]$SkipDrive
)
```
- Forwards `-Date` and `-SkipDrive` to the underlying `refresh_<sport>_pack.ps1`.
- Fails closed on `$LASTEXITCODE -ne 0`.
- Executes `scripts/organize_desktop_today.py --sport <SPORT>` upon clean completion.

### B. Core Pack Refresh Scripts (`refresh_<sport>_pack.ps1`)
All refresh scripts accept standardized parameters:
```powershell
param(
    [string]$Date = "",           # Slate date YYYY-MM-DD (default: Eastern today)
    [switch]$SkipPipeline,        # Re-export from existing data only (no live pipeline)
    [switch]$SkipDrive,           # Skip copy to G:\My Drive\today (offline/dry-run)
    [string]$ScratchOut = "",     # Write filtered CSV to custom path
    [switch]$ForceDrive,          # Force Drive publish even when -ScratchOut is set
    [switch]$SkipInjuryFilter,    # Skip injury / ruled-out filter
    [double]$MinDiskSpaceGB = 5.0 # Pre-flight C: storage capacity gate
)
```

---

## 3. Windows Scheduled Tasks Automation Matrix

Automated daily pack refreshes run twice per day across all sports:

| Task Name | Sport | Scheduled Time (ET) | Purpose | Executed Command |
| :--- | :--- | :--- | :--- | :--- |
| `Sports_NFL_Pack_Refresh_1130` | NFL | **11:30 AM** | Midday line movement & early injury filter | `powershell.exe ... -File "...\scripts\run_nfl_pack_refresh.ps1"` |
| `Sports_NCAA_Pack_Refresh_1200` | NCAA | **12:00 PM** | Midday line updates & early game locks | `powershell.exe ... -File "...\scripts\run_ncaa_pack_refresh.ps1"` |
| `Sports_NBA_Pack_Refresh_1230` | NBA | **12:30 PM** | Shootaround injury reports & matinee tips | `powershell.exe ... -File "...\scripts\run_nba_pack_refresh.ps1"` |
| `Sports_NFL_Pack_Refresh_1630` | NFL | **04:30 PM** | Late injury designations & prime-time lines | `powershell.exe ... -File "...\scripts\run_nfl_pack_refresh.ps1"` |
| `Sports_NCAA_Pack_Refresh_1700` | NCAA | **05:00 PM** | Confirmed inactives & evening game lines | `powershell.exe ... -File "...\scripts\run_ncaa_pack_refresh.ps1"` |
| `Sports_NBA_Pack_Refresh_1730` | NBA | **05:30 PM** | Confirmed starting lineups & evening locks | `powershell.exe ... -File "...\scripts\run_nba_pack_refresh.ps1"` |

### Managing Scheduled Tasks
To install, re-register, or verify all 6 scheduled tasks in Windows Task Scheduler:
```powershell
& "C:\Users\dasil\Dev\GitHub\outlier\scripts\install_pack_refresh_tasks.ps1" -Force
```

### Top-of-Hour Concurrency & SQLite Lock Prevention
When an Antigravity scheduled sidecar or manual refresh runs near a scheduled task window (e.g. `12:00 PM` or `5:00 PM ET` for NCAA), first check for an already-running `run_<sport>_pack_refresh.ps1` / `refresh_<sport>_pack.ps1` process via `Get-CimInstance Win32_Process`. If the Windows Scheduled Task is actively running, wait for it to complete (using the `schedule` timer tool) before invoking `refresh_<sport>_pack.ps1` to avoid `sqlite3.OperationalError: database is locked`.

---

## 4. Outlier API Cognito Session Self-Healing Runbook

When any Outlier scraper or pipeline fails with `HTTP 403: Forbidden`:

### Cause:
The AWS Cognito access token stored in `config/.outlier_session/api_bearer_token.txt` or `storage_state.json` has expired (`exp` timestamp passed).

### Automated Resolution:
Execute a Cognito `REFRESH_TOKEN_AUTH` request using the stored refresh token:
```python
import json, urllib.request, shutil
from pathlib import Path

session_dir = Path("config/.outlier_session")
ss_path = session_dir / "storage_state.json"
token_path = session_dir / "api_bearer_token.txt"

with open(ss_path, "r", encoding="utf-8") as f:
    ss = json.load(f)

refresh_token = None
for origin in ss.get("origins", []):
    for item in origin.get("localStorage", []):
        if "refreshToken" in item.get("name", ""):
            refresh_token = item.get("value")
            break

if not refresh_token:
    raise RuntimeError("No refresh token found in storage_state.json")

req_data = json.dumps({
    "AuthFlow": "REFRESH_TOKEN_AUTH",
    "ClientId": "3f7jndf6b4o9oo56m3r3s8fqqh",
    "AuthParameters": {"REFRESH_TOKEN": refresh_token}
}).encode("utf-8")

req = urllib.request.Request(
    "https://cognito-idp.us-east-1.amazonaws.com/",
    data=req_data,
    headers={
        "Content-Type": "application/x-amz-json-1.1",
        "X-Amz-Target": "AWSCognitoIdentityProviderService.InitiateAuth"
    }
)

with urllib.request.urlopen(req) as resp:
    res = json.loads(resp.read().decode("utf-8"))
    auth_res = res["AuthenticationResult"]
    access_token = auth_res["AccessToken"]
    id_token = auth_res.get("IdToken")

# Update storage_state.json and bearer token file
for origin in ss.get("origins", []):
    for item in origin.get("localStorage", []):
        name = item.get("name", "")
        if "accessToken" in name:
            item["value"] = access_token
        elif "idToken" in name and id_token:
            item["value"] = id_token

with open(ss_path, "w", encoding="utf-8") as f:
    json.dump(ss, f, indent=2)

token_path.write_text(access_token, encoding="utf-8")
print("Cognito session refreshed successfully.")
```

---

## 5. Antigravity In-Chat Automation & Reporting

### A. Native Scheduled Sidecars
Native Antigravity automations located in `~/.gemini/config/sidecars/<id>/sidecar.json` execute on game days:
- `daily-nba-pack-refresh` (Daily at 12:30 PM & 5:30 PM ET)
- `daily-ncaa-football-pack-refresh` (Tue-Sat at 12:00 PM & 5:00 PM ET)
- `daily-nfl-pack-refresh` (Sun, Mon, Thu, Sat at 9:00 AM & 4:00 PM ET)

Each sidecar runs `agentapi new-conversation`, executing the pack refresh and rendering:
- Active row counts and ruled-out injury exclusions
- Game totals projections and line movement
- Top prop edge board and graded value plays in markdown tables
- Google Drive and local Desktop Today publication paths

### B. Windows Runner Chat Notification
When running via Windows Task Scheduler or background automation, passing `-SpawnAntigravityChat` or setting `$env:SPAWN_ANTIGRAVITY_CHAT = "1"` automatically invokes:
```powershell
& "C:\Users\dasil\.gemini\antigravity\bin\agentapi.bat" new-conversation --title="[Sport] Pack Refresh ([Date])" -- "<Prompt>"
```
This spawns a fresh Antigravity chat session so the user can see the latest refresh results and injury alerts directly in the Antigravity UI.

---

## 6. Postgame Audit Runners & Automated Self-Correction

All nightly postgame audits run via dedicated Windows Task Scheduler tasks and Antigravity sidecars:
- **NBA**: `Sports_NBA_Audit_0230` -> `scripts/run_nba_audit.ps1` -> `daily-nba-postgame-audit` sidecar (02:30 AM ET)
- **NCAA**: `Sports_NCAA_Audit_0200` -> `scripts/run_ncaa_audit.ps1` -> `nightly-ncaa-football-postgame-audit` sidecar (02:00 AM ET)
- **NFL**: `Sports_NFL_Audit_0300` -> `scripts/run_nfl_audit.ps1` -> `postgame-nfl-prediction-audit` sidecar (03:00 AM ET)

### Automated Self-Correction Workflow
Before running `auto_correct_audit.py`, ensure the full synthesized postgame audit markdown (including the Rules table, `KEEP / CHANGE / REMOVE` Master Playbook, and Priority Improvements) has been written to the report file on disk (e.g., `cfb-analytics/data/reports/<DATE>/<DATE>-nightly-audit.md`), since `run_nightly_audit.py` writes only a Section 1 stub.
Every postgame audit runner and sidecar concludes by running:
```powershell
python scripts/auto_correct_audit.py --sport <SPORT> --date <DATE>
```

`auto_correct_audit.py` handles:
1. **Multi-Layout Parsing**: Dynamically parses both 17-section (NBA) and 12-section (NFL/NCAA) audit formats, supporting both `### 1.` headers and `1. **` numbered lists.
2. **Multi-Directory Discovery**: Searches `reports/<SPORT>`, `reports/audits`, and `cfb-analytics/data/reports`, automatically prioritizing comprehensive slate audits over single matchup reports.
3. **Directive Extraction**:
   - **Betting Rules**: Section 12 (NBA) or Section 9 (NFL/NCAA).
   - **Master Playbook**: Section 13 (NBA) or Section 10 (NFL/NCAA), categorized as `KEEP`, `CHANGE`, or `REMOVE`.
   - **Priority Improvements**: Section 14 (NBA) or Section 11 (NFL/NCAA).
4. **Automated Hard-Wiring into SKILL.md**:
   Persists rules into `config/<sport>_audit_rules.json` and updates the active sport's `SKILL.md` (`nba-master-betting-pipeline/SKILL.md`, `nfl-game-script/SKILL.md`, or `cfb-analytics/SKILL.md`) under `## Active Audit Directives & Playbook (Self-Corrected)`, ensuring subsequent pregame runs immediately enforce audit learnings.

---

## 7. Architectural Invariants

1. **Publication Hold Scoping**:
   `Assert-PublicationHold` gates external distribution to Google Drive (`if ($shouldPublish)`). It must never terminate offline generation, test passes, or `-SkipDrive` staging.
2. **Fail-Closed Extra Packs**:
   If an extra pack CSV is empty after a pipeline run where games were scheduled, the script must warn and refrain from publishing 0-row packs unless an explicit off-season or no-games condition is verified.
3. **Desktop Today Synchronization**:
   Every pack refresh must conclude with `scripts/organize_desktop_today.py --sport <SPORT>` to maintain structured deliverables under `C:\Users\dasil\OneDrive\Desktop\Today\Fresh_Data\<SPORT>\`.
4. **Audit Self-Correction Guarantee**:
   Postgame audits must never conclude without invoking `scripts/auto_correct_audit.py`. Reporting without self-correction is incomplete.
