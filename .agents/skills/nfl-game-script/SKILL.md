---
name: nfl-game-script
description: >-
  Extract, model, and calibrate NFL game scripts and player propositions using the outlier_nfl
  pipeline. Reports are rendered by outlier_nfl.matchup.render_matchup_markdown. Covers consensus
  line selection, 3-scenario game script modeling, and post-game reconciliation against actual box scores.
---

# NFL Game Script & Calibration Runbook

Use this skill when tasked with generating pregame betting game scripts, analyzing high-probability props, or reconciling post-game outcomes for NFL slates.

## 0. Mandatory Pre-Flight Active Roster & Offseason Verification Gate
Before executing any game script generation, prop recommendation, or qualitative matchup analysis:

1. **Load Authoritative Depth Charts:**
   - Call `outlier_nfl.roster.get_team_depth_chart(away_team)` and `outlier_nfl.roster.get_team_depth_chart(home_team)`.
   - Verify starting quarterbacks, primary ball-carriers, slot/perimeter receivers, and tight ends against `data/NFL/normalized/nfl_rosters_latest.json`.
2. **Cross-Check Offseason Player Movements:**
   - Consult `OFFSEASON_MOVES_2026` in `outlier_nfl/roster.py` for any player who changed teams.
   - Enforce that no player is referred to by their former franchise or depth chart role (e.g. Kenneth Walker III is on KC, Daniel Jones is starting on IND, A.J. Brown is on NE, Hollywood Brown is on PHI, Keenan Allen is on IND, Romeo Doubs is on NE, Rico Dowdle & Michael Pittman Jr. are on PIT, Tua Tagovailoa is on ATL / Malik Willis starting on MIA).
3. **Automated Markdown Text Gate:**
   - Prior to writing or rendering the final game script report markdown:
     ```python
     from outlier_nfl.roster import validate_analysis_text_for_roster_errors
     errors = validate_analysis_text_for_roster_errors(report_md)
     if errors:
         raise ValueError(f"Game Script Roster Violation: {errors}")
     ```
   - If any violation is found, fail closed and correct the player attribution before presenting the script to the user.

## 1. Data Ingestion & Slate Extraction
Execute the standalone Outlier NFL pipeline for the target date:
```powershell
python -m outlier_nfl.pipeline --date YYYY-MM-DD
python -m outlier_nfl.pipeline --date YYYY-MM-DD --window snf --generate-game-script
```
- Outputs are persisted to `data/NFL/normalized/nfl_games_YYYY-MM-DD.json` and `nfl_props_YYYY-MM-DD.json`.
- The pipeline runs completely decoupled from `outlier_scrapers`.
- **Refresh the tape from real box scores first:** `python -m outlier_nfl.pipeline --date YYYY-MM-DD --refresh-tape` (or standalone `python scripts/pull_nflverse_tape.py --before YYYY-MM-DD`). It rebuilds `data/NFL/tape/prior_week.json` from nflverse per-game team stats + schedules, averaging every completed game before the slate date (`--tape-last-n N` for recent form only), keeps the old file as `prior_week.prev.json`, and sets role fields (qb/rb1/te/wr_deep outside WR/wr_slot slot WR) from the latest nflverse depth chart on or before the slate date, skipping players Out/Doubtful on that week's injury report (existing tape roles only fill gaps). The inactive list is written under `inactive` and passed to the matchup engine per game. Each team also gets league-relative `pass_rush` (PFR pressures per opponent dropback, `62 + 15*z`) and `qb_grade` (listed starter's play-weighted ESPN QBR, `70 + 12*z`) grades on the engine's 70/60 thresholds, with raw `pressure_rate`/`qbr` kept for auditing; teams without data keep the sack / pass-yard proxies. A failed fetch logs a warning and keeps the existing tape/roles.
- **External metrics** (`outlier_nfl/external/`): live runs also write `nfl_external_metrics_<date>.json` with nflverse Next Gen Stats player-weeks (time-to-throw, CPOE, RYOE, separation), play-by-play team-week offense/defense EPA, success rate and pass-rate-over-expected, and per-game closing spread/total/moneylines, roof, temp, wind, rest and referee (`spread_line` > 0 = home favored). Cached 24h under `data/NFL/cache/external`; fixture replays skip it.
- **Weather** (`outlier_nfl/weather.py`, live runs only): Open-Meteo forecast at the home stadium for kickoff..+3h, written to `nfl_weather_<date>.json` and added as a `Weather:` note. Open-air only (fixed roofs DET/LV/MIN/NO/SoFi skipped; retractable ARI/ATL/DAL/HOU/IND only when the schedule says `open`; neutral sites skipped). Sustained wind >=12 mph tags `WEATHER_WIND` (-0.06 pass volume), >=15 mph `WEATHER_WIND_HIGH` (-0.10, plus +0.04 RB rush / TE receptions), rain >=60% and >=1 mm `WEATHER_WET` (-0.05), floor -0.15, applied to each team's QB, outside WR (slot WR at half) via the matchup-signal path. Sizes come from nflverse 2019-2025 outdoor games (passing -5.7% at 12-15 mph, -9.5% at >=15; rushing +3.9%).
- **Player usage** (`outlier_nfl/usage.py`, live runs only): nflverse player-weeks + ffopportunity expected yards before the slate week, written to `nfl_player_usage_<date>.json`. `VACATED_TARGETS` (+0.10 targets/rec/rec yds for teammates with >=8% share when a >=18% target-share player is newly Out/Doubtful), `VACATED_CARRIES` (+0.25 HIGH rush att/yds for RBs with >=10% carry share when a >=35% back is newly out), `EFFICIENCY_HOT` (-0.10 fade when rec/rush yds run >25% above expected) and `EFFICIENCY_COLD` (+0.08 when >25% below). **Conflicts:** when an `EFFICIENCY_HOT`/`EFFICIENCY_COLD` signal and any other signal on the same prop point opposite ways, the regression signal wins; the opposing signal is dropped (no adjustment, no tier bump) and recorded as `OVERRIDDEN_<tag>`. Same-direction signals stack; conflicts without a regression signal still net out. "Newly" = played the team's last game; otherwise recent shares already reflect the absence. No recent-trend signal: last-2-week usage predicted worse than the season average. Sizes backtested on 2023-2025.
- **Every slate matchup is analyzed before props are calibrated.** Drop prior-week unit tape at `data/NFL/tape/prior_week.json` (or `latest.json`) using `{ "week": N, "season": 2026, "teams": { "KC": { "rush_yards", "opp_rush_yards_allowed", "rush_offense", "rush_defense", "pass_offense", "pass_defense", "pass_rush", "qb_grade", "sacks", "qb", "rb1", "te", "wr_slot", "wr_deep" } } }`.
- Matchup scripts land in `data/NFL/normalized/nfl_matchup_scripts_YYYY-MM-DD.json`. Mismatch tags (`MATCHUP_RUSH_MISMATCH`, `MATCHUP_PASS_SUPPRESS` = opposing pass rush grade >= 70 -> QB `PASSING_TIMES_SACKED` OVER +0.08 (retargeted from PASS_YDS UNDER, which pass rush does not predict), `MATCHUP_COVERAGE_LEAK`, `MATCHUP_FADE`) stack onto consensus player props with volume adjustments alongside deficit-risk / shell / hit-rate calibration.
- `--generate-game-script` writes **one markdown file per matchup** under `reports/NFL/YYYY-MM-DD_<AWAY>_<HOME>_Game_Script.md`.

## 2. Game Script & Consensus Prop Generation
`outlier_nfl.matchup.render_matchup_markdown` renders each matchup. `--generate-game-script` (section 1) is the entry point: the pipeline builds one `MatchupScript` per game, passes the quoted environment from `NflGameScriptGenerator.extract_game_environment`, and writes `reports/NFL/YYYY-MM-DD_<AWAY>_<HOME>_Game_Script.md`. There is no standalone game-script CLI.

```python
from outlier_nfl.matchup import render_matchup_markdown

report_md = render_matchup_markdown(script, env=env, props=event_props, date="YYYY-MM-DD")
```

Each matchup file includes:
1. **Highest-probability script** from prior-week tape mismatches (rush vs leaky run D, pass rush vs weak QB, slot/TE vs leaky secondary) stacked on consensus lines.
2. **Matchup-tagged player props** with volume adjustments (`MATCHUP_RUSH_MISMATCH`, `MATCHUP_PASS_SUPPRESS`, `MATCHUP_COVERAGE_LEAK`, `MATCHUP_FADE`). Deficit-risk and deep-threat haircuts are not reversed.
3. **Three canonical scenarios** labeled BASE/ALT from the selected script type:
   - Front-runner grind (favorite RB, under total)
   - Competitive one-score
   - Shootout / upset (the Over-total path)

## 3. Multi-Factor Prop Prediction & Re-Basing Protocol
Never select or recommend props purely off an isolated L5 hit rate. All player proposition predictions must satisfy five analytical pillars:

1. **Multi-Window Hit Rate Convergence:**
   - Require **L5 >= 80%** *and* **L10 >= 70%–80%** simultaneously, backed by consistent season-long snap and target shares.
   - Guard against alternate ladder distortion where books offer inflated odds on synthetic lines.
2. **Line Movement & Market Breadth:**
   - Filter for balanced two-way liquidity across minimum 3–5 regulated sportsbooks (DraftKings, FanDuel, BetMGM, Caesars, Fanatics).
   - Verify line stability and juice within standard margins (`-145` to `+115`).
   - Track steam movement and opening vs. current line/odds divergence to confirm sharp market agreement.
3. **Compiled Outlier & Matchup Stats:**
   - Ingest Outlier's `teamComparison` metrics (offensive passing/rushing efficiency, 3rd down conversion %, red zone efficiency %).
   - Match defensive coverage schemes against receiver route trees (e.g. intermediate slot receivers against two-high Cover-2/Cover-4 zones).
4. **Injury & Personnel Vacancy Analysis:**
   - Cross-reference official injury reports and IR designations (e.g., vacated touches when RB1 or WR1 is out).
   - Reallocate target and rush share to direct beneficiaries rather than relying on stale multi-game averages.
5. **Weather & Venue Environmental Calibration:**
   - Open-air precipitation and sustained winds $\ge 12\text{--}15\text{ mph}$ demand downward volume adjustments on deep vertical passing in favor of tight end checkdowns and power rushing.
   - Domed/controlled venues (NRG, Mercedes-Benz, AT&T) preserve maximum offensive pace and perimeter separation.

## 4. High-Probability Prop Tiering & Scope Invariants
When categorizing filtered props:
- **Full-Game Scope Invariant:** Only propositions with `scope in (None, "", "full_game")` are eligible for `TIER_1_ANCHOR` or `TIER_2_STRONG` ratings, or inclusion in `nfl_high_prob_props_*.json` and `nfl_only.csv`.
- **Micro-Period Rejection:** Quarters (`first_quarter`, `second_quarter`, `third_quarter`, `fourth_quarter`) and halves (`first_half`, `second_half`) carry high small-sample noise and must remain `STANDARD`.
- **Explicit Period Labeling:** If non-full-game lines are ever displayed or exported, they must explicitly state their scope in the selection string (e.g. `REC_YDS (fourth_quarter)`).
- **Tier-1 Alpha Anchors:** Full-game props with L5 >= 80%, L10 >= 80%, strong multi-book consensus (8+ books), and favorable tactical matchups (e.g. Cole Kmet Over 1.5 Rec vs. blitz-heavy defense, Michael Wilson Over 3.5 Rec in dome).
- **Goal-Line TD Scorers:** Target undisputed goal-line ball-carriers with implied probability >= 60% in high-total environments (Team Total >= 24.0).
- **Floor Ladder Foundations:** Alternate lines offering 85%–92% implied probability used strictly as foundational anchors in correlated parlay builds.

## 5. Post-Game Reconciliation & Calibration
**Signal scorecard (run the morning after each slate):** `python scripts/nfl_signal_scorecard.py --date YYYY-MM-DD` grades every signal in `nfl_matchup_scripts_<date>.json` against nflverse box scores: direction vs the player's own prior average (with same-week baselines, since most players finish under their average) and vs the slate's full-game consensus line (alternate ladder lines are never used). Writes `reports/NFL/<date>_Signal_Scorecard.md` and appends to `data/NFL/scorecard/ledger.jsonl` (re-running a date replaces its rows), so per-signal hit rates accumulate week over week.

When a game concludes:
1. Retrieve official box scores (via Outlier API or verified boxscore feeds).
2. Reconcile game lines (Spread, Total, Team Totals) and individual player props.
3. Apply the 3 Game Script Calibration Rules (Underdog RB Deficit Discount, Two-High Shell Target Divergence, and Multi-Window Re-Basing) to update future projections.

---

## Auto-Hardwired Postgame Audit Directives (NFL — Latest Audit: 2026-11-29)

### Active Audit-Derived Rules (Section 12)
1. **`NFL-RULE-101`: Environmental Wind Ceiling Cap on Game Totals & ADoT**: When an open-air stadium forecast projects sustained winds >= 10.0 mph with gusts exceeding 20.0 mph, the pipeline must apply a mandatory -15.0% ceiling haircut to game total projections and cap maximum fair total output at 41.5 points. Furthermore, the pipeline is strictly forbidden from recommending Game Total OVER wagers in these environments regardless of raw simulation edge.
2. **`NFL-RULE-102`: Underdog Running Back Floor Deflation Under Negative Game Script**: Alternate rushing or scrimmage floor props on running backs playing as road underdogs of +7.0 points or greater must not be recommended at thresholds exceeding 35.0 total scrimmage yards. When a team trails by two scores, designed running back touches experience a non-linear collapse, invalidating historical median baselines.
3. **`NFL-RULE-103`: Internal Game Script Congruence Invariant**: The pipeline execution engine must enforce arithmetic and tactical consistency across recommended markets for the same game. Specifically, the engine is barred from publishing a Game Total OVER recommendation in any contest where the starting quarterback is rated an Approved Grade-1 Alpha UNDER on passing touchdowns (e.g., Minshew Under 0.5 Pass TDs vs. ARI/SEA Over 39.5).
4. **`NFL-RULE-104`: Receiver Floor ADoT & Target Depth Qualification**: Alternate receiving yard floor props exceeding 50.0 yards (e.g., JSN 59.5 at -500) must possess a seasonal Average Depth of Target (ADoT) >= 9.5 yards and an expected yard-per-catch (YPC) baseline >= 11.0. High-volume slot receivers whose route tree relies on short checkdowns and horizontal screens fail to provide a safe yardage floor in adverse weather or conservative game scripts.
5. **`NFL-RULE-105`: Favorite Running Back Carry Inflation in Projected Blowouts**: Under wagers on running back rushing attempts for favored teams (spread <= -3.0) facing bottom-10 rush defenses must incorporate a +2.5 attempt buffer for potential second-half garbage-time clock-killing volume (as observed with Woody Marks' 18 carries vs 16.5 line in Houston's 44-22 victory). 

### Active Master Playbook State (Section 13 — KEEP / CHANGE / REMOVE)
- **KEEP**:
  - **Quarterback Pass TD Under 0.5 Against Elite Pass Rushes**: Identifying compromised starting quarterbacks facing top-10 pressure rates with depleted wide receiver rooms (Gardner Minshew II +175) is our highest-yielding proprietary edge (+85.8% EV).
  - **Multi-Back Committee Carry Unders**: Exploiting market lag on backfield carry share splits (Rachaad White Under 10.5 carries at -101) provides superior win probability (80.2%) compared to consensus lines.
  - **Deep Downfield Receiver Floor Ladders**: Recommending alternate floor receiving yards for perimeter wide receivers with elite separation against zone shells (Christian Watson 29.5 yds, Kayshon Boutte 9.5 yds).
  - **Quarter-Kelly Bankroll Sizing on Straight Plays**: Capping single-game straight exposure at 1.50% of bankroll generated +4.11 units of profit while completely insulating the bankroll against derivative parlay variance.
- **CHANGE**:
  - **Cross-Slate Alternate Floor Parlay Construction**: Restrict multi-leg floor parlays to a maximum of 3 legs, and strictly ban combining road underdog running backs (Jeanty) with weather-compromised slot receivers (JSN).
  - **Game Total Simulation Weighting for Weather**: Elevate wind gust metrics from an informational tag to a hard downward parameter on passing efficiency and game total projections.
  - **Trench Pass-Rush Modeling vs. Mobile QBs**: When modeling defensive pass-rush sack props, discount projected sacks by 30% if the opposing quarterback possesses 4.65 or faster scramble speed or the offense operates heavy max-protect schemes (Michael Penix Jr. 0 sacks).
- **REMOVE**:
  - **Negative-Correlation Slate Builds**: Completely eliminate the practice of publishing contradictory game-script wagers within the same contest (e.g., QB Pass TD Under 0.5 alongside Game Total Over).
  - **Minus-Money Alt Props on Underdog RBs Worse than -250**: Ban standalone or parlay alternate lines worse than -250 on running backs whose teams are significant underdogs (+7.0 or greater).

### Active Top 5 Priority Improvements (Section 14)
1. **Automated Cross-Market Congruence Guard**: Implement a pre-publication validation check in `outlier_nfl` that automatically rejects game total recommendations that contradict player prop volume directions in the same game. Prevent publishing Game Total Over alongside Starting QB Pass TD Under.
2. **Dynamic Wind Gust Total Suppressor**: Calibrate the weather engine to automatically cap game total projections at 40.0 points when stadium wind gusts exceed 20.0 mph. Apply a -20% downward modifier to receiver yardage medians in high-wind outdoor venues.
3. **Underdog Game-Script Volume Deflator**: Program a non-linear volume discount on running back rush attempts and scrimmage yards for underdogs of +7.0 or greater. Model early-down rush play frequency dropping by 40% when trailing by 10+ points in the second half.
4. **Target Depth Qualification Filter for Alternate Floors**: Require that any player prop alternate receiving floor above 50.0 yards have a proven minimum ADoT of 9.5 yards and YPC of 11.0. Eliminate horizontal-screen receivers from high-juice floor parlay consideration.
5. **Garbage-Time Rush Volume Buffer on Spread Favorites**: Incorporate an automated +2.0 carry penalty to running back attempt Under models when the player's team is favored by 3.5 or more points against a weak opponent. Prevent clock-killing volume from turning winning Under wagers into bad-beat losses.

## 6. Week 6 Postgame Calibration Rules (Methods Requiring Immediate Refinement & Retired Practices)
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
