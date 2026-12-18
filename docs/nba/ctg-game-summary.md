# CTG Game Summary emails

Cleaning the Glass emails subscribers a nightly recap (`ben@sm.cleaningtheglass.com`, subject
`Game Summary: M/D/YY`, about 06:00 ET, NBA only, in-season). `outlier_nba.ingest.ctg_summary`
turns those emails into a local, as-of-safe table. Ruling 2026-12-08: private modeling use of
subscriber email content is accepted, as with the Drive CTG files.

## What the email carries

| Field | Use | Caveat |
|---|---|---|
| Score, home/away | Join key to ESPN | Joined by teams, date +/- 1 and **both** scores; orientation is ESPN's |
| Favourite, spread, result | Coarse closing spread; ATS error per game | Book and time unknown; no total, no moneyline |
| Records | Sanity check | |
| Garbage-time minutes | Blowout-risk calibration (Phase 3) | A missing line is stored as `NULL`, not 0 |
| Players "better/worse than typical" | Diagnostics, minutes-shock tags (Phase 2) | **Selected on the outcome.** Absence does not mean typical. Not a model input |

## Setup (once, in your Google account)

1. In Drive, create `CTG_GAME_SUMMARY` inside the NBA hub (`NBA_ROOT`).
2. Open script.google.com, create a project, paste `scripts/gas/ctg_game_summary_to_drive.gs`, set
   `FOLDER_ID`.
3. Run `backfillAll` until it logs `done` (loads the history), then run `installDailyTrigger` once.
   Authorize Gmail read and Drive when prompted.

## Daily use

```powershell
python -m outlier_nba.cli ctg-summary-sync
python -m outlier_nba.cli ctg-summary-closing --out ctg_spreads.csv
```

`ctg-summary-sync` reports `rejected`, `unparsed_lines`, `suspect_games` and
`newest_age_hours`. **Check the first real file the script writes:** Gmail's plain-text body can
differ from the markdown-style text in the test fixtures, and any line the parser does not
recognise is listed under `unparsed_lines` rather than guessed at. A stale warning means the
trigger stopped or the subscription lapsed (CTG has sent "past due" notices before). Offseason
gaps are normal.

`ctg-summary-closing` writes the `market/closing.py` column layout with moneylines blank.
`closing.lines_from_csv` needs moneylines and ignores these rows by design; read them with
`ctg_summary.spread_lines_from_csv`. Rows whose numbers disagree (`suspect`) are not exported.

## Phase 2: post-settle minutes tags

```powershell
python -m outlier_nba.cli ctg-summary-minutes --since 2026-10-20 --out minutes_tags.json
```

Joins settled NBA player-prop decisions in the feedback ledger (opened `mode=ro`, never
migrated or written) to the stored emails by Eastern game date and player name. Each prop gets
`low_minutes`, `high_minutes`, `foul_trouble` (5+ fouls) and/or `garbage_time` (CTG filtered
minutes out of that game), or `listed_no_flag` / `not_listed`. Output goes to stdout or a file
you name; the command refuses a path under `calibration/` or `data/`. A name on two teams the same
day is skipped, not guessed.

Read the tags as a clue to why a bet missed, not a rate. CTG lists only players whose box score was
far from typical, so `not_listed` means *not listed*, never *normal minutes*, and tag rates among
wins versus losses are biased. The tags exist only after the game: never feed them to a pack,
price or desk prompt.

## Phase 3: blowout risk versus the spread (gated)

```powershell
python -m outlier_nba.cli ctg-summary-blowout --out blowout.json
```

Tests whether the quoted spread's size predicts that CTG filtered garbage time out of the game,
better than the base rate, **out of sample**. Report only: nothing is wired to a minutes model,
pack, price or the desk.

* Target: at least **two minutes** of filtered garbage time (`MIN_GARBAGE_SEC = 120`; a real
  email shows `0:15 of garbage time`, a tail and not a blowout). A missing garbage-time line is read as *none* (counted under
  `null_garbage_assumed_zero`); `--drop-null-garbage` drops those games instead. **Confirm the
  assumption on real history first:** if CTG omits the line for other reasons too, the rate is
  understated. The two modes disagreeing is the warning sign.
* Model: one-feature logistic regression on the spread size, refit at most weekly, always on
  strictly earlier game days.
* Gate (pre-registered, constants at the top of `track/blowout_calibration.py`): at least 150
  training games before the first prediction and 200 out-of-sample games, a better Brier score than
  the base rate, and a paired improvement of at least 2 standard errors. `PASS` / `FAIL` /
  `INSUFFICIENT`. In tests the gate passed on a real signal 30 of 30 times and on pure noise 0
  of 30 times.
* A `PASS` permits *studying* the curve inside a minutes model (with its own test). It does not
  change any price. Spread is of unknown book and time.

Expect `INSUFFICIENT` until the Apps Script backfill has loaded the history.

## Real Apps Script text format (verified against 20 sampled Drive files)

- `getPlainBody()` hard-wraps at about 78 columns and leaves a trailing space at each soft break; links sit on their own `<url>` lines. The parser joins soft-wrapped lines first (`_unwrap`); a blank line always ends a paragraph.
- Overtime games read `AWAY 124 @ HOME 125 (OT)` or `(2OT)`. The suffix is accepted and discarded.
- Sample result: 20 files, 0 unparsed lines, 0 suspect games. This is a sample, so run the full sync locally and check `unparsed_lines`, `rejected` and `suspect_games`.

## Null audit (is a missing garbage-time line really "none"?)

```bash
python -m outlier_nba.cli ctg-summary-blowout --null-audit
```

- Descriptive only, not a gate. Prints null rate by spread bucket and by month, and how many null games have final margins as large as games that did print garbage time (p10 margin).
- Nulls look like real zeros if the null rate rises as spreads shrink, is steady across months, and few null games have blowout-sized margins.
- A step change in `by_month` is a format artifact: rerun the gate from after the step.
- `--drop-null-garbage` conditions on the outcome (only games with a printed line stay), so a FAIL there is not clean evidence either.
