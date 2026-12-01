# Session Handoff: daily automated debug review (2026-11-30, agent `claude`)

1. **Last commit**: `e85e306` — `docs(nfl): correct the games-played index comment now a gate reads it`.
   **PR**: https://github.com/DaSilvaDub/outlier/pull/442 (branch `claude/inspiring-fermat-oxxg75`).

2. **Files touched**: `outlier_nfl/pipeline.py` (one comment), `.agent-log/HANDOFF.md`.

3. **What the review covered**: everything changed since the 2026-11-29 handoff — #438/#439
   (`nflverse_games_played` gate in `best_bets.py`, NBA Outlier injuries shadow in
   `outlier_nba/outlier_feeds.py` / `team_run.py`) plus the five bootstrap markers. Bootstrap used
   the cloud/sandbox path from AGENTS.md (no `pwsh` in this container): all 5 markers present,
   tree clean at `2853929`.

4. **No bugs found.** The gate is correct end to end: `effective_trials` is
   `min(window, games_played)`, `_historical` is pure so the shadow's second call for
   `prior_base_p` is safe, `_name_key` is the *same* function on the index-build (`usage.py`) and
   lookup (`best_bets.py`) sides (so lookups really hit), and `UPGRADE_B_GATES` drives `legacy()`,
   `with_gates`, `from_dict` and the backtest arms consistently. NBA injuries call
   `fetch_team_injuries(LEAGUE, team_id)`, which matches the **shared** client's `(league, team_id)`
   signature — note the NFL client's is reversed, `(team_id, league)`; the NBA run uses the shared
   one, so this is fine today but is a footgun if the clients are ever swapped.

5. **The one fix**: `outlier_nfl/pipeline.py:616` said `# shadow only: a failure here never touches
   usage or the card`. False since 6423479 — the on-by-default gate reads `inputs.games_index`, so a
   failure there sends the card back to the assumed 17-game window (the thing the 2026-11-29
   decision exists to stop; the replay moved 2,133 picks and flipped 46 PROVISIONAL to REJECTED).
   Comment now states that and points at `audit.games_played_shadow.loaded`. No behaviour change.

6. **Verification**: `pytest` 3984 passed / 6 skipped (provider suites excluded per house rule);
   `mypy outlier_scrapers outlier_nfl outlier_nba` clean (201 files); `pyright` same three packages
   0 errors; ruff on `outlier_nfl/pipeline.py` before vs after the edit — identical rule set, no new
   findings; targeted suites (games-played shadow, NFL pipeline, Upgrade B trial) 54 passed.
   No reasoning or desk runs.

   *Gotcha for the next agent*: `pyright` must be given the interpreter that has numpy
   (`pyright --pythonpath <venv>/bin/python`), or every `NDArray[np.float64]` alias in `outlier_nba`
   reports `Variable not allowed in type expression` — 104 phantom errors. CI is fine because
   `requirements.txt` starts with `-e .`, which installs numpy into the same env.

   *Also*: the PreToolUse reasoning guard matches `pytest ... test_reasoning` etc., so the CI
   `--ignore=` list cannot be typed literally. Build it with a glob
   (`ls tests/test_*reason*.py tests/test_*research*.py tests/test_claude_synth*.py`) instead of
   using the `DESK_OK` bypass.

7. **Flagged, not changed** (detail in PR #442):
   - **`ruff>=0.5.0` is unpinned.** Ruff 0.16.5 enables 413 rules by default where 0.5 enabled ~40,
     so the repo shows 931 findings. `make lint` runs `--fix` on changed files, so touching
     `outlier_nfl/pipeline.py` and running it reorders the entire import block — including imports
     moved *above* the deliberate `sys.stdout.reconfigure` guard. Ruff is in no CI workflow, so this
     is developer-workflow only. `requirements.txt` already floors mypy at 2.3.1 for exactly this
     class of problem; ruff wants the same treatment, or an explicit `[tool.ruff.lint] select`.
   - **NBA injury statuses are exact-match frozensets** (`OUT_STATUSES` / `UNCERTAIN_STATUSES`), so
     `"ir"`, `"inactive"` or `"Injured Reserve - Designated to Return"` count as neither out nor
     uncertain and leave no trace in the row. The NFL side handles compound labels in
     `injuries.is_ruled_out`. Not verified against a live NBA payload, so not called a bug — but
     settle it **before** these columns feed the slate report's F10 gate (the open question in the
     2026-11-29 handoff).
   - **`shadow.games_played` still reports `version: 1`** although #439 changed its meaning (new
     `APPLIED` status, new `prior_base_p` key, `applied` can now be true, audit key renamed
     `would_move_gt_5pts` -> `moved_gt_5pts`). Nothing reads it today, but the trial doc asks for a
     before/after-merge comparison and both sides say version 1.

8. **Next steps** (unchanged from 2026-11-29, nothing here consumed them): NCAAF feeds still
   unwired in the separate `cfb-analytics` repo; the NBA F10-gate decision on Outlier injuries is
   still open; judge the games-played gate's picks before and after #439 separately, or ablate with
   the backtest arm `all_but:nflverse_games_played`.
