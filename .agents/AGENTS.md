
## Codebase Quirk: `normalizer.implied_probability()`
When working with `outlier_scrapers`, note that `normalizer.implied_probability(price)` returns a **percentage** (e.g., `52.5` for -110), NOT a decimal probability (e.g., `0.525`). If you are passing this value into a field that expects a standard `[0, 1]` probability (such as those checked by `feedback.py`), you must divide the result by 100.

## Codebase Quirk: Push Probability Adjustments
When working with probabilities in `pack.py`, `game_totals.py`, or similar projection modules, consensus probabilities derived from devigged line odds (e.g., `devig_decimal` or `p_over_headline`) are conditional on a definitive win/loss (i.e., assuming no push occurs). To determine the true absolute win probability for a given side, you must multiply the conditional probability by `(1.0 - push_prob)`. Ensure this adjustment is made before populating probability output columns (like `model_prob` or `market_consensus_prob`) or feeding them into final sizing/edge calculations, otherwise the sizing logic will dangerously overestimate the edge on push-capable lines.

## Codebase Quirk: Outlier API JSON Control Characters
When using `json.loads()` to parse raw responses from the Outlier API (e.g., in `api.py`), ALWAYS pass `strict=False`. The upstream API occasionally returns invalid unescaped control characters in string fields, which will crash the standard `json.loads()` parser if strict mode is enforced.

## Codebase Quirk: NFL Consensus Line Selection vs. Alternate Ladders
When extracting player props from `data/NFL/normalized/nfl_props_*.json`, the Outlier dataset often contains multiple alternate ladder lines (e.g., +750 to -900 odds) and exchange quotes for the same player and market. Never pick the consensus line solely by `sum(len(books))`, as alternate ladders can aggregate large book counts across non-standard lines. Always enforce a balanced two-way market check: both `OVER` and `UNDER` must exist within normal betting juice (`-220 <= odds <= +180`), minimizing the deviation from -110. For touchdown markets (`ANYTIME_TD`), select `line == 0.5` and `position == 'OVER'`.

## Codebase Quirk: NFL Prop Scope Gating (Full-Game vs. Micro-Periods)
Micro-period props (quarters `first_quarter`, `second_quarter`, `third_quarter`, `fourth_quarter`, and halves `first_half`, `second_half`) carry extreme small-sample variance and must NEVER qualify for `TIER_1_ANCHOR` or `TIER_2_STRONG` confidence tiers in `outlier_nfl.calibration`. Only props with `scope in (None, "", "full_game")` may be assigned anchor tiers or exported into `nfl_high_prob_props_*.json` and `nfl_only.csv`. Additionally, any downstream display or export must include the scope label (e.g. `REC_YDS (fourth_quarter)`) if non-full-game props are ever presented, preventing period lines (such as a 14.5 yard 4th-quarter receiving line or 55.5 yard 1st-quarter passing line) from masquerading as full-game lines.

## NFL Game Script Calibration Heuristics (Learned from BUF 41 - DET 31 & Slate Re-Basing)
1. **Deficit-Risk Discount on Road Underdog RB Rushing Lines:** If a team is a road underdog (+4.5 or greater) facing a high-scoring favorite (Team Total >= 28.0), apply a **15% downward volume haircut** to the running back's projected rushing attempts and yardage. When an underdog falls behind by two scores, run volume collapses; pivot exposure to **Anytime TD** or **Receiving Props**, which remain active in catch-up mode.
2. **Two-High Shell Target Divergence in Comeback Mode:** When a favorite establishes a multi-score lead, defenses play deep two-high Cover-2/Cover-4 shells. This neutralizes vertical perimeter deep threats (aDOT >= 14.0, e.g. Jameson Williams), while funneling increased target volume (+20%) to intermediate slot receivers (e.g. Amon-Ra St. Brown) and pass-catching tight ends (e.g. Sam LaPorta).
3. **Multi-Window Hit Rate Re-Basing & Multi-Book Liquidity:** Never select or recommend a prop based solely on an isolated L5 hit rate (avoiding small-sample noise and alternate-ladder bait). A valid selection requires:
   - **Hit Rate Convergence:** L5 >= 80% *and* L10 >= 70%–80%, anchored by stable season snap/usage baselines.
   - **Balanced Line Movement & Consensus:** Quoted across multi-book consensus (minimum 3–5 regulated books) within standard two-way juice (-145 to +115), confirming sharp market validation rather than synthetic bookmaker ladders.
4. **Compiled Situational Factors (Injuries, Matchups, Weather):** Every prediction must cross-reference:
   - **Vacated Usage:** Reallocated target/rush share when key personnel are inactive or on IR.
   - **Opponent Defensive Efficiency:** Matchups against specific coverage shells and defensive front weaknesses (e.g., zone run defense vs. man perimeter).
   - **Environmental Calibration:** Outdoor wind (>12–15 mph) or precipitation haircuts on vertical passing vs. dome/controlled venue pace upgrades.
5. **Active Roster & Offseason Movement Authority Invariant:**
   - **Zero-Tolerance for Hallucinated Team Affiliations:** Never infer NFL player-team affiliations from historical pre-training memory. Always query and anchor strictly to `outlier_nfl.roster.get_team_depth_chart(team)`, `outlier_nfl.roster.get_starting_qb(team)`, and the verified Outlier normalized feed `data/NFL/normalized/nfl_rosters_latest.json`.
   - **Mandatory Pre-Flight Text Validation:** Any assistant response, game script, betting report, or analysis discussing NFL personnel MUST be checked against `outlier_nfl.roster.validate_analysis_text_for_roster_errors(text)`. If any player is attributed to a former franchise (e.g. A.J. Brown on PHI, Hollywood Brown on KC, Walker on SEA, Rodgers on NYJ/GB, Jones on NYG, Richardson starting), execution must halt or correct immediately.
   - **Authoritative 2026 Core Anchors:**
     - **IND:** Starting QB Daniel Jones (Anthony Richardson is NOT starting); WR Keenan Allen, Josh Downs, Alec Pierce; TE Tyler Warren; RB Jonathan Taylor.
     - **KC:** Starting QB Patrick Mahomes; Lead RB Kenneth Walker III; WRs Rashee Rice, Xavier Worthy, Justin Watson; TE Travis Kelce.
     - **NE:** Starting QB Drake Maye; WRs A.J. Brown (WR1), Romeo Doubs, DeMario Douglas; TE Hunter Henry; RB Rhamondre Stevenson.
     - **PHI:** Starting QB Jalen Hurts; WRs DeVonta Smith, Hollywood Brown, Dontayvion Wicks; RB Saquon Barkley, Tank Bigsby; TE Dallas Goedert.
     - **PIT:** Starting QB Aaron Rodgers; WRs DK Metcalf, Michael Pittman Jr.; RBs Jaylen Warren, Rico Dowdle; TE Pat Freiermuth.
     - **TB:** Starting QB Baker Mayfield; RBs Bucky Irving, Kenny Gainwell; WRs Mike Evans, Chris Godwin Jr., Emeka Egbuka.
     - **MIN:** Starting QB Carson Wentz; RBs Aaron Jones Sr., Jordan Mason; WRs Justin Jefferson, Jordan Addison, Jauan Jennings.
     - **NO:** Starting QB Tyler Shough; RBs Travis Etienne Jr., Alvin Kamara; WR Chris Olave; TE Juwan Johnson, Noah Fant.
     - **TEN:** Starting QB Cam Ward; RBs Tony Pollard, Tyjae Spears; WRs Calvin Ridley, Carnell Tate, Wan'Dale Robinson.
     - **BUF:** Starting QB Josh Allen; RB James Cook III; WRs DJ Moore, Khalil Shakir; TE Dalton Kincaid.
     - **WAS:** Starting QB Jayden Daniels; WRs Terry McLaurin, Stefon Diggs; RB Brian Robinson Jr.
     - **DAL:** Starting QB Dak Prescott; RB Javonte Williams; WRs CeeDee Lamb, George Pickens.
     - **SEA:** Starting QB Sam Darnold; WRs Jaxon Smith-Njigba, Cooper Kupp; RB Zach Charbonnet; TE AJ Barner.
     - **CHI:** Starting QB Caleb Williams; RBs D'Andre Swift, Kyle Monangai; WRs Rome Odunze, Luther Burden III, Kalif Raymond; TE Colston Loveland.
     - **CLE:** Starting QB Deshaun Watson; RBs Quinshon Judkins, Jaleel McLaughlin; WRs KC Concepcion Jr., Jerry Jeudy; TE Harold Fannin Jr.
     - **ATL:** Starting QB Cooper Rush; RBs Bijan Robinson, Tyler Allgeier; WRs Drake London, Darnell Mooney, Jahan Dotson; TE Kyle Pitts Sr.
     - **GB:** Starting QB Jordan Love; RBs MarShawn Lloyd, Josh Jacobs; WRs Christian Watson, Jayden Reed; TEs Tucker Kraft, Jonnu Smith.
     - **MIA:** Starting QB Malik Willis (Tua Tagovailoa is NOT on Miami; signed with ATL); RBs De'Von Achane, Jaylen Wright, Raheem Mostert; WRs Tyreek Hill, Jaylen Waddle, Malik Washington; TE Julian Hill.
6. **Week 6 Postgame Audit & Game-State Calibration Invariants (`R-INJ-01`, `R-TOT-01`, `R-PROP-01..04`):**
   - **`R-INJ-01` (In-Game Injury Exit Attribution & Anti-Overreaction Rule):** When auditing postgame misses on primary starters (`>= 75%` snap baseline) who record `<= 2` targets/touches alongside a backup replacement spike (e.g. `Terry McLaurin` catching `1` pass for `27` yds [`54.5%` of `49.5` line] before exiting injured, while backup `Treylon Burks` logs `4/66` = `93` combined boundary yds), classify the wager as **`SOUND PROCESS / IN-GAME INJURY VARIANCE`**. Never downgrade an Alpha WR1 (`Heuristic #9`) or invent a post-hoc target-share penalty off an in-game injury exit.
   - **`R-TOT-01` (2nd-Half Clock-Bleed Haircut & 1st-Half Derivative Priority):** When a simulated halftime margin reaches `>= 10` points, apply a `-1.0` drive per team (`-18%` 2H scoring) clock-bleed haircut to 2nd-half projections. Prioritize **1st-Half Totals & 1H Team Totals** (`6W-1L`, `+73.0%` ROI, `0.1` pt mean error) over Full-Game Unders to eliminate 4Q hurry-up and Overtime bad beats (`PIT @ TB` `38` reg pts -> `45` OT pts).
   - **`R-PROP-01` (Underdog Hurry-Up & Shootout QB Pass-Under Ban):** Never recommend `PASS_COMP UNDER` or `PASS_ATT UNDER` on a road underdog QB of `+6.0` or greater facing a favorite projected for `>= 27.0` pts (`Jayden Daniels 29/40` trailing `20-3`), or on any underdog QB in a `SHOOTOUT` script (`Model Fair Total >= 51.0`, `Kirk Cousins 23/41`).
   - **`R-PROP-02` (Underdog Committee RB Attempt Over Ban):** Require `>= 65%` season carry share before recommending `RUSH_ATT OVER` on any road underdog of `+4.5` or greater (`Omarion Hampton 7 carries` in a `50/50` split trailing `19-3`).
   - **`R-PROP-03` & `R-PROP-04` (Longest-Play Under Priority & Wind Contradiction Veto):** Prioritize `LONG_RUSH UNDER` (`<= 15.5`) and `LONG_REC UNDER` (`<= 24.5`) in wind/two-high/stout-front matchups (`6W-0L`, `100%`), and hard-block `OVER` on `LONG_REC`, `LONG_PASS`, or `PASS_YDS >= 275.5` when `WEATHER_WIND` (`>= 12 mph`) is active.
   - **Active Starter vs. Backup Depth-Chart Quarantine (`Filter C` & `Filter E`):** Never recommend `OVER` props on backup TE2/RB2/WR4 personnel (e.g. `Jake Tonges` when `George Kittle` is active) whose `L5/L10` hit rates are inflated by temporary injury-fill-in games, and quarantine any `UNDER` on a backup/committee RB (`Kendre Miller 20 carries`, `Kaelon Black 34 yds`) with fragile blowout/relief upside.

## Windows PowerShell Python Execution & UTF-8 Console Encoding
1. **Avoid Complex Quotes in Terminal One-Liners:** In Windows PowerShell, running inline Python scripts (`python -c "..."`) with nested quotes or `$()` frequently fails with parser errors. Write scratch scripts to `<appDataDir>\brain\<conversation-id>/scratch/` instead.
2. **Stdout Encoding Constraint:** Python on Windows defaults stdout to `cp1252`, which raises `UnicodeEncodeError` when printing Unicode characters like `↳` (`\u21b3`) or em-dashes `—`. Scripts that print formatted output must call `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` and favor standard ASCII text.

## Codebase Quirk: Feedback Database Path (`feedback.sqlite3`)
The authoritative SQLite database for Outlier decisions, snapshots, and settlements is `feedback.sqlite3` (NOT `feedback.db`). On Windows it lives in local data, `%LOCALAPPDATA%\outlier\calibration\feedback.sqlite3`, not in the checkout. Always use `outlier_scrapers.paths.FEEDBACK_DB_PATH` (aliased as `feedback_db.DEFAULT_DB_PATH`) when querying or running raw diagnostics; never build the path from `PROJECT_ROOT`.

There is ONE ledger shared by every local worktree and clone, on purpose: `calibration/*.sqlite3` is gitignored, so a per-checkout path would give each worktree an empty ledger that the enforce gate reads while `daily_job` writes elsewhere. `paths.FEEDBACK_DB_PATH` resolves, in order: (1) `OUTLIER_FEEDBACK_DB` env var; (2) `%LOCALAPPDATA%\outlier\calibration\feedback.sqlite3` whenever `LOCALAPPDATA` is set; (3) the canonical checkout `C:\Users\dasil\Dev\GitHub\outlier\calibration\feedback.sqlite3` when that directory exists; (4) `PROJECT_ROOT/calibration/feedback.sqlite3` (Linux CI / cloud sandboxes). SQLite's `-wal`/`-shm` sidecars sit next to whichever file wins.

Why local data: the canonical checkout sits behind a cloud-sync filter (pinned attribute, `.fuse_hidden*` and `* (1)` conflict copies) that truncates large SQLite writes. The in-repo ledger was corrupted on 2026-08-22, 08-25, 09-01 and 10-21 (the last killed a pack build with "database disk image is malformed"). `AppData\Local` is per-user (so every worktree still shares it) and never synced.

Migration: `python -m outlier_scrapers.feedback migrate-ledger` copies the in-repo ledger to local data with SQLite's backup API, runs `PRAGMA integrity_check`, compares `market_snapshots`/`decisions`/`settlements`/`pack_snapshot_memberships` row counts, and only then renames the original `feedback.migrated-<date>.sqlite3` (kept, never deleted). It is idempotent, refuses to overwrite an existing local ledger, and refuses while the old file has a non-empty `-wal` (a pipeline is running). Run it with no pipeline running. Until it has run, `feedback_db.initialize_database` (every writer) and the enforce gate raise `paths.LedgerMigrationRequired` instead of silently starting an empty ledger; the same happens if the local ledger later goes missing while an archived `feedback.migrated-*` exists. A 0-byte local file (left by a bare `sqlite3.connect`) counts as missing, so raw connects elsewhere cannot disarm the guard; prefer `feedback_db.open_database` or check `exists()` first. A run that dies after archiving leaves `feedback.sqlite3.migrating`; re-running the command re-verifies it against the archive and finishes. The guard only covers the local-data default: an explicit `--db` or `OUTLIER_FEEDBACK_DB` is the caller's choice. Agent caveat: in Claude Code desktop on this machine the Bash tool virtualizes writes under `%LOCALAPPDATA%` (the PowerShell tool and Task Scheduler see the real disk), so a migration or pipeline run through the Bash tool can write a ledger nobody else sees. Run `migrate-ledger` and ledger-writing pipelines from the PowerShell tool or a real terminal, and verify AppData state with PowerShell.

Feedback reports did NOT move: `paths.FEEDBACK_REPORT_DIR` (`OUTLIER_FEEDBACK_REPORT_DIR`, else canonical `calibration/reports/latest`, else `PROJECT_ROOT`). They are small, regenerated each run and meant to be browsed in the checkout. Tests never touch the real ledger: `tests/conftest.py` redirects these defaults to `tmp_path` and makes `sqlite3.connect` refuse the real paths, the local-data one included (opt out with `@pytest.mark.uses_real_ledger`).

## Codebase Quirk: Test Pack Fixtures & Directory Naming Invariant
Never create test or benchmark directories in `packs/` using pure date digits (e.g., `packs/2099-07-07`). `organize_today_run2.py` scans `packs/` for all directories matching `d.name.replace("-", "").isdigit()` and selects `subdirs[-1]` as the latest slate. Any test fixture directory in `packs/` MUST be prefixed with an underscore or text (e.g., `_test_fixture_2099-07-07`) so production export scripts ignore it.

## MLB Strikeout Modeling Heuristics: Opponent Handedness K-Rate Split
When projecting pitcher strikeouts or auditing candidate edges, always check the opposing lineup's specific strikeout rate against the pitcher's handedness (vs LHP or vs RHP), rather than their overall team K-rate. Teams with pronounced splits (e.g., strikeout-heavy righty-dominant lineups facing a soft-tossing southpaw) consistently outperform baseline projections by +0.5 to +1.0 Ks.

## Exchange Alpha vs. Thin Liquidity Filter Calibration
When an exchange book (Prophetx or Novig) offers a player prop line that is a full integer/rung lower than consensus retail sportsbooks (e.g., 4.5 on Prophetx vs. 5.5 on DraftKings/FanDuel), do not treat this solely as a disqualifying `thin_liquidity` trap. Cross-reference whether the consensus higher line also carries positive projection support; if so, the discounted exchange line represents genuine market alpha.

## Codebase Quirk: `outlier_nfl/external/` Stub Adapter Pattern
`outlier_nfl/external/__init__.py` imports adapters by name (currently `ngs`, `pbp`, and `schedule`). If a new adapter name is added to that import block but the corresponding `.py` file does not exist, the entire `outlier_nfl` package fails to import with a `ModuleNotFoundError`.

**Rule:** Every adapter referenced in `outlier_nfl/external/__init__.py` MUST have a corresponding module file in that directory. The minimal stub pattern is:

```python
def fetch(client, season: int, through_week: int = 22):
    """Stub — returns empty records until a real provider is wired up."""
    return {"records": []}
```

When adding a new adapter name to `__init__.py`, always create the stub file in the same commit. The pipeline treats missing external data gracefully (falls back to `[]`), so stubs are always safe to ship.

## NFL Sportsbook Alternate Floor Props Calibration (Hard Rock Bet & Dynamic Ladders)
Never use static, arbitrary thresholds (such as fixed 50 rush / 50 rec / 200 pass) across all NFL players. Sportsbooks like Hard Rock Bet set custom alternate floor ladders based on individual player tier and consensus expectations (e.g. Joe Burrow's lowest available alternate passing line is 224.5, Derrick Henry's lowest alternate rushing line is 64.5, and JSN's lowest alternate receiving line is 64.5, whereas other players have ladders starting at 149.5, 174.5, 199.5, 39.5, or 49.5).
1. **Dynamic Floor Evaluation:** The pipeline evaluates each player's true available floor lines on the target book (`HARDROCK`, with retail consensus fallback).
2. **Floor Confidence Formula:** Composite confidence blends historical stability (`L10` 35%, `L5` 30%, `Season` 15%), safety cushion below consensus line (`cushion_ratio` 10%), book implied probability / juice (10%), and situational weather/script calibration (penalizing passing in >=15 mph winds / rain and upgrading rush volume).
3. **Comparative Floor Selection:** If an elite player clearing a higher floor line (e.g., Joe Burrow OVER 224.5 or Derrick Henry OVER 64.5) demonstrates higher hit rate convergence (L5 100%, L10 80%–90%) and a larger cushion below their consensus median than a lower-volume player clearing a 199.5 or 49.5 line, the elite player must be selected and ranked higher.
4. **Automated Exports:** The pipeline exports `data/NFL/exports/nfl_alt_floors_{date}.json`, `data/NFL/exports/nfl_alt_floors.csv`, and `reports/NFL/{date}_Alt_Floors.md`, featuring Top 3 in Passing, Top 3 in Rushing, Top 3 in Receiving, and an overall Master Confidence Rank 1–9.
5. **Minimum Multi-Window Convergence Gate (`R-ALT-01`):** Only candidates with **`L5 >= 80%` AND `L10 >= 70%`** (plus active primary starter status) qualify for the Master Confidence Rank 1–9 board (`PARLAY_ONLY` anchors meeting this gate went `13W - 0L` [`100%`] across Week 6).

## Codebase Quirk: Refresh Task DAG Dependencies & Atomic JSON Writes
In `outlier_scrapers/refresh_plan.py`, tasks running in the concurrent thread pool must declare ALL upstream input feeds in `depends_on`. For example, `cards` consumes `props`, `line_movement`, `insights`, and `games` (which generates `games_enrichment`). If a dependency is missing, concurrent tasks will read files while they are actively being written. Furthermore, all JSON exporters must use `outlier_scrapers.utils.safe_write_json()` rather than raw `open(path, "w")` to ensure atomic file replacement with fsync and lock retries on Windows.

## Windows Pytest Execution Constraint (`--basetemp=.pytest_temp`)
On Windows in this workspace, default `pytest` execution frequently crashes with `PermissionError: [WinError 5] Access is denied: 'C:\Users\dasil\AppData\Local\Temp\pytest-of-dasil'`. Always execute pytest with the local temp directory argument:
`pytest --basetemp=.pytest_temp [target_tests]`

## Week 6 Postgame Calibration & Pipeline Refinement Rules
1. **2nd-Half Monte Carlo Possession Modeling (R-TOT-01):**
   - When |1H margin| >= 10.0 pts, apply dynamic 2nd-Half Clock-Bleed Haircut (-1.0 drive per team in 2H / -18% 2H scoring haircut), preventing +4.2 pt FG over-projection.
2. **Underdog QB Pass Completion/Attempt Unders (R-PROP-01):**
   - Ban `PASS_COMP` / `PASSING_COMPLETIONS` `UNDER` and `PASS_ATT` / `PASSING_ATTEMPTS` `UNDER` on `+6.0` or greater underdogs and in `SHOOTOUT` scripts (`>= 51.0` total).
3. **Underdog RB Attempt Overs (R-PROP-02):**
   - Require `>= 65%` carry share before recommending `RUSH_ATT OVER` on any road underdog of `+4.5` or greater (`UNDERDOG_RB_ATT_MIN_CARRY_SHARE = 0.65`).
4. **Alpha WR1 Target-Share Threshold (R-PROP-05):**
   - Raise `ALPHA_WR1_SCRIPT_PROOF` threshold to `>= 28%` target share (`ALPHA_WR1_MIN_TARGET_SHARE = 0.28`).
5. **Hard Rock Alternate Floor Filter (R-ALT-01):**
   - Enforce strict `L5 >= 80%` (`MIN_FLOOR_L5_HIT_RATE = 0.80`) and `L10 >= 70%` (`MIN_FLOOR_L10_HIT_RATE = 0.70`) minimum in `outlier_nfl/alt_floors.py` so 20%-60% L5 candidates are never ranked.
6. **Retire Stacking Full-Game Unders with 1H Unders in Weather (REMOVE #1):**
   - Express low-total/high-wind unders via 1st-Half Unders (or cap total game-under exposure at `1.0u` split `75%` 1H / `25%` FG). Never stack Full-Game Under + Team-Total Under on top of 1H Under.
7. **Retire Contradicting Matchup/Weather Tags with Raw Historical Hit Rates (REMOVE #2 / R-PROP-04):**
   - Never override an active `WEATHER_WIND` (`>= 12 mph`) or `SHOOTOUT` tag solely because L5/L10 hit rates are 80%. Hard-block explosive pass/receiving OVERs (`LONG_REC`, `LONG_PASS`, and `PASS_YDS / PASS_RUSH_YDS OVER >= 275.5`).
8. **Retire Unfiltered Injury-Row Counts in Matchup Ranking Narratives (REMOVE #3 / R-DATA-01):**
   - Cap game-day inactives at `<= 7` (`MAX_GAMEDAY_INACTIVES = 7`). Filter cumulative weekly injury feed rows (38-51) to verified defensive starters out or non-offensive game-day inactives. Ensure Scenario 1 front-runner team matches projected winner.
9. **In-Game Injury Exit Attribution (R-INJ-01):**
   - When a recommended prop fails due to an early in-game injury exit (e.g., Terry McLaurin exiting in Q1 on track to clear), audit and label the recommendation as an unavoidable injury event rather than a model calibration flaw.





> Implementation status: R-TOT-01 is an optional scenario helper; the pregame model does not yet simulate halftime outcomes or apply this haircut. Historical audit counts and ROI above are unverified saved observations, not prospective validation or wagering approval.
