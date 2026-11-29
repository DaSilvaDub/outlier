# Phase 2d: Cleaning the Glass target, pre-registered A/B (PILOT, one season)

Run 2026-11-29 on branch `claude/nba-ctg-data-handling-0a08e3` (code through `627babf`).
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

The paired intervals come from an ad hoc script (not committed) that rebuilds both arms exactly
as `run_backtest` does and calls `track/metrics.py` (`paired_log_loss_diff`,
`clustered_log_loss_diff`, 2,000 resamples). It reproduces both saved reports exactly: sim log
loss 0.6047547 / 0.6019880 and sim total bias 0.4303 / 1.7307 match to every printed digit.

## Results (sim, 2025-26)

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

* **Pilot:** one season, one run, the pre-registered `--no-tune` arm only. The plan also calls
  for a tuned run (the target can change the best `lam`/`tau`); it was not run.
* **Partial coverage:** about 90% of scored games have a CTG target; the rest, and all earlier
  seasons, use the ESPN target. Mixed targets within the walk-forward are part of what was
  measured.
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
