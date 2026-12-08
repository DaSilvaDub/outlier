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

## Not done yet

Phase 3: garbage-time / blowout calibration against the spread, behind a walk-forward test.
Nothing here reaches pricing or the desk.
