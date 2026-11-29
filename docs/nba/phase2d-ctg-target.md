# Phase 2d: Cleaning the Glass target, pre-registered A/B (PILOT, one season)

Run 2026-11-29 on branch `claude/nba-ctg-data-handling-0a08e3` (first pilot at `627babf`; re-run with `4c64632`).
Plan: `docs/plans/2026-11-08-ctg-integration.md`, Task 12.

**Result: the CTG target is NOT adopted.** This is a **pilot, n = one season (2025-26)**. It is
not a basis for adopting or rejecting CTG for good, because rule 3 could not be run and the CTG
history is only one season long. Two of the four pre-registered rules fail on the point
estimates or intervals, so the default stays the ESPN target.

## Question and decision rule (written before any result)

Does fitting the ridge on CTG's garbage-time-filtered per-game efficiency, where a game has
one, beat the ESPN box-score target out of sample? Adopt for live shadow pricing only if **all**
hold on the scored window:

1. Paired log-loss gain of sim(CTG) over sim(ESPN) on home-win probability has a 95% interval
   above zero, resampling **dates** and resampling **games**.
2. Margin MAE and total MAE do not get worse (point estimate), and |total bias| <= 0.5.
3. On the SBRO overlap (2018-19 to 2022-23), the market gap shrinks and its interval excludes
   the old point estimate.
4. Calibration ECE does not rise by more than 0.005.

## Data

* **Games:** the local ESPN store (copied to scratch, not modified): 2024-25 and 2025-26 are
  complete (2025-26: 1,231 regular season, 85 postseason, 6 play-in). Scored window: 2025-26,
  `n = 1,322` games. Tune season 2024-25, run with `--no-tune`.
* **CTG:** `ctg-sync --season 2025-26` over the Drive hub, read-only (owner ruling 2026-11-08):
  **59 files imported, 14 rejected as mislabeled (all hold Toronto's games), 7 skipped
  unusable.** Same counts as the 2026-11-08 survey.
* **Reconciliation to ESPN:** **1,189 ESPN games** received a CTG target (`alt_target_games`),
  about 90% of the 1,322 scored games. 2,017 CTG log rows matched. **No team was flagged:**
  every one of 26 teams with a log matched ESPN on 100% of its rows (gate: 95%).
* **No SBRO:** there is no closing-line overlap for 2025-26, so no `--sbro`.

## Commands

Both arms use the same store, seed (17), draws (4,000) and parameters; they differ only in
`--ctg-store`. Outputs went to a scratch directory, never under `data\` or `calibration\`.

```
python -m outlier_nba.cli backtest --seasons 2025-26 --tune-season 2024-25 --no-tune --store <games.sqlite3> --out <arm_espn.json>
python -m outlier_nba.cli backtest --seasons 2025-26 --tune-season 2024-25 --no-tune --store <games.sqlite3> --ctg-store <ctg.sqlite3> --out <arm_ctg.json>
```

The paired intervals now come from the committed `outlier_nba/track/ctg_ab.py` (both arms are
built by `backtest.fit_arm`, the same builder `run_backtest` uses; tests in
`tests/test_nba_ctg_ab.py`). It runs tuned or untuned arms and reports three windows: all scored,
regular season, and only the games that have a CTG target. The first pilot used an ad hoc script
that was never committed; the figures in "Results (first pilot)" below came from it.

```
python -m outlier_nba.track.ctg_ab --seasons 2025-26 --tune-season 2024-25 [--tune] --ctg-store <ctg.sqlite3> --store <games.sqlite3> --out <result.json>
```

## Results (first pilot, untuned, sim, 2025-26)

| Metric | ESPN target | CTG target |
|---|---|---|
| Log loss, all scored (n = 1,322) | 0.6048 | 0.6020 |
| Log loss, regular season (n = 1,231) | 0.6020 | 0.5989 |
| Brier, all scored | 0.2080 | 0.2068 |
| ECE, all scored | 0.0472 | 0.0397 |
| ECE, regular season | 0.0492 | 0.0386 |
| Margin MAE, all scored | 11.505 | 11.447 |
| Total MAE, all scored | 14.941 | 15.284 |
| Total bias (pred - actual), all scored | +0.430 | +1.731 |
| Total MAE, regular season | 15.052 | 15.414 |
| Total bias, regular season | +0.204 | +1.660 |
| Margin bias, all scored | +0.068 | +0.406 |

Paired log-loss gain of CTG over ESPN (positive means CTG is better):

| Window | Mean | 95% CI, resampling games | 95% CI, resampling dates (groups) |
|---|---|---|---|
| All scored (n = 1,322) | +0.00277 | [-0.00026, +0.00592] | [-0.00030, +0.00582] (212 dates) |
| Regular season (n = 1,231) | +0.00312 | [-0.00034, +0.00643] | [-0.00012, +0.00628] (165 dates) |

## Decision against each rule

| Rule | Outcome | Evidence |
|---|---|---|
| 1. Paired log-loss gain, both resamplings | **FAIL** | Point estimate is positive, but every interval includes zero (best case: lower bound -0.00012) |
| 2. MAE not worse, |total bias| <= 0.5 | **FAIL** | Margin MAE improves (11.505 to 11.447), **total MAE worsens** (14.941 to 15.284), and total bias is +1.731 against a 0.5 limit |
| 3. Market gap on SBRO overlap | **NOT RUN** | No SBRO overlap exists for 2025-26 |
| 4. ECE rise <= 0.005 | **PASS** | ECE falls (0.0472 to 0.0397) |

Rules 1 and 2 fail, rule 3 could not be tested: **keep the ESPN target.** The log-loss, Brier,
ECE and margin figures lean toward CTG, but none of that is distinguishable from zero here.

## Re-run with the committed script (untuned and tuned)

Run 2026-11-29 after rebuilding the games store from the local ESPN cache (`backfill --stage
build`, no network) and re-syncing CTG (59 imported, 14 rejected, 7 skipped, same as before).
Same seed (17), 4,000 draws, 2,000 resamples. **Reproduction caveat:** the untuned arm matches
the first pilot to four digits on log loss but not exactly (total bias +0.4303 / +1.7307 then,
+0.4326 / +1.7329 now), so the rebuilt store may differ slightly from the one the first run used.

Untuned, 2025-26:

| Window | n | Log loss ESPN / CTG | Paired gain, games CI | Paired gain, dates CI | Total bias ESPN / CTG | Total MAE ESPN / CTG | ECE ESPN / CTG |
|---|---|---|---|---|---|---|---|
| All scored | 1,322 | 0.6048 / 0.6019 | +0.00285 [-0.00021, +0.00597] | [-0.00020, +0.00591] | +0.43 / +1.73 | 14.94 / 15.28 | 0.047 / 0.039 |
| Regular season | 1,231 | 0.6021 / 0.5989 | +0.00313 [-0.00033, +0.00645] | [-0.00011, +0.00630] | +0.20 / +1.66 | 15.05 / 15.41 | 0.049 / 0.039 |
| CTG-covered only | 1,189 | 0.6097 / 0.6069 | +0.00273 [-0.00045, +0.00600] | [-0.00067, +0.00602] | +0.47 / +1.98 | 14.97 / 15.33 | 0.040 / 0.034 |

Tuned (each arm tunes on its own target; both chose identical parameters, including a 1600-game
level-correction half-life), 2025-26:

| Window | n | Log loss ESPN / CTG | Paired gain, games CI | Paired gain, dates CI | Total bias ESPN / CTG | Total MAE ESPN / CTG | ECE ESPN / CTG |
|---|---|---|---|---|---|---|---|
| All scored | 1,322 | 0.5972 / 0.5983 | -0.00109 [-0.00516, +0.00306] | [-0.00529, +0.00302] | +1.00 / +5.66 | 14.99 / 16.07 | 0.036 / 0.033 |
| Regular season | 1,231 | 0.5941 / 0.5949 | -0.00080 [-0.00547, +0.00368] | [-0.00521, +0.00352] | +0.84 / +5.67 | 15.10 / 16.21 | 0.031 / 0.034 |
| CTG-covered only | 1,189 | 0.6027 / 0.6037 | -0.00099 [-0.00527, +0.00337] | [-0.00564, +0.00340] | +1.12 / +6.00 | 15.01 / 16.17 | 0.035 / 0.032 |

Rules 1 and 2 fail in every window, tuned and untuned. Rule 4 passes in every window (the
largest ECE rise is the tuned regular season, 0.0309 -> 0.0341 = +0.0032, inside the 0.005
tolerance). Rule 3 is still not run. The decision is unchanged: **keep the ESPN target.**

* The untuned result holds on the CTG-covered games alone, so the ~10% of games without a CTG
  target are not what hides or creates the effect.
* Tuning does not rescue CTG: the log-loss gain turns slightly negative and CTG's total bias
  grows to about +5.7. The slow level correction chosen by tuning cannot absorb the CTG level
  shift within one season. This is consistent with the transition-lag hypothesis below but does
  not prove it.

## Post-hoc diagnostics (exploratory, NOT part of the decision)

Run after seeing the results above, to understand the total-bias failure. These splits were not
pre-registered; treat them as hypotheses for a larger run. Regular-season games only; thirds are
by date order; total bias is sim total minus actual.

| Season third | n | Total bias ESPN | Total bias CTG | Mean level correction ESPN | Mean level correction CTG |
|---|---|---|---|---|---|
| 1 | 411 | +0.455 | +3.916 | +0.378 | -0.947 |
| 2 | 410 | +2.016 | +2.890 | -0.070 | -2.832 |
| 3 | 410 | -1.859 | -1.832 | +0.091 | -2.927 |

| Actual margin | n | Total bias ESPN | Total bias CTG | Total MAE ESPN | Total MAE CTG |
|---|---|---|---|---|---|
| 0-9 | 530 | -0.363 | +1.130 | 15.789 | 16.106 |
| 10-19 | 420 | +1.112 | +2.665 | 14.362 | 14.811 |
| 20+ | 281 | -0.083 | +1.157 | 14.691 | 15.011 |

What this suggests (not proven):

* **A start-of-season transition lag, not a permanent level problem.** The CTG arm's level
  correction learns an offset of about -2.9 per 100 by the second and third thirds, and by the
  third the total biases are equal (-1.832 vs -1.859). The gap is concentrated in the first
  third (+3.916 vs +0.455), where the correction had only reached -0.947. The 2025-26 ratings
  start from a prior fitted on the ESPN target for 2024-25, so the CTG target arrives as a
  level shift the correction has to catch up to. Only 2025-26 has CTG logs, so the prior cannot
  be fitted on CTG. More CTG history would test this directly.
* **The extra total bias is not specific to blowouts.** It appears in every margin bucket
  (+1.5, +1.6, +1.2 points above ESPN), and the 20+ bucket is not worse than close games. This
  does not support the earlier worry that garbage-time filtering mainly distorts lopsided games.
  The measured effect looks like a level shift. That worry is untested beyond this pilot.
* No standard errors or intervals were computed for these splits, and each cell holds only a few
  hundred games of noisy total scores. Read them as hypotheses to test on a larger run, not as
  findings.

## Caveats

* **One season:** 2025-26 only, one seed. The tuned run is done (see above); a multi-season
  A/B needs CTG game logs for earlier seasons.
* **Partial coverage:** about 90% of scored games have a CTG target; the rest, and all earlier
  seasons, use the ESPN target, so the walk-forward mixes targets. The "CTG-covered only" window
  above scores only the covered games and gives the same answer.
* **Possession definition and weights:** CTG efficiency uses CTG's possession definition and
  excludes garbage time. The ridge weights stay ESPN full-game possessions, an approximation
  (CTG logs carry no possession count). Outcomes are judged on full-game ESPN scores.
* **`Spread` column:** the book and timestamp are unknown; it is stored as metadata only and
  was never an input.
* **Mislabeled source files:** 14 of 80 game-log files hold Toronto's games under another
  team's name and were rejected at import; 7 were unusable. The 1,189-game coverage comes from
  the remaining files.
* **Data not in git:** only aggregates are recorded here. No CTG rows are committed.
* **Access:** how new CTG data is obtained is still undecided (Task 0, second question).
  The one-season Drive history cannot support a full A/B; that needs team game logs for
  2016-17 onward.
* **Process note:** the sync gate (`report-sync.ps1`) did not reach `REPORT STATUS: OK` in the
  session that produced this run (canonical checkout diverged from origin/master).
