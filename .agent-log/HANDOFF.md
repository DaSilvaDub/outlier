# Session Handoff: Daily Debug Review (2026-11-29, agent `claude`)

1. **Work**: Automated daily debug/code-health review on branch
   `claude/inspiring-fermat-lb2ljn`. Cloud STEP 0 done: tree clean, in sync with
   `origin/master` (`e2cded6`, 0 ahead / 0 behind), all 5 upgrade markers present
   (`player_id`, `round_robin_then_fill`, `CANDIDATES_HEADER`, `decisions.csv` in
   `pack.py`; `_acquire_writer_lock` in `daily_job.py`). Reviewed everything merged
   since the 2026-11-28 review (`3ef91e4..e2cded6`, 57 commits, 103 files,
   +5997/-703): the new NFL Outlier shadow feeds (#430/#433, `outlier_feeds.py`,
   `api.py`, pipeline + best_bets wiring), NFL publication gating and exposure caps
   (#423/#429), `official_availability.py` / `availability.py`, the NBA
   Outlier-first pregame price capture (#425/#427/#428, `ingest/pregame_odds.py`),
   the CTG ridge target (#431, `ctg_cli.py`, `ingest/ctg_reconcile.py`), the NBA
   nightly audit evidence guard (#424), and the ~25 numbered one-line fixes
   (#350/#351/#369/#371/#376/#403-#420).

2. **Change made** (1 fix + regression tests, 2 files): `outlier_nfl/outlier_feeds.py`
   — the five feed index functions ran *outside* the `try` in `_league_feed` /
   `_event_feed`, so a dict payload with an unexpected nested shape raised out of
   `fetch_outlier_feeds` and out of `NflPipeline.run` (`pipeline.py:774`, not
   wrapped). An optional shadow feed could abort a **live pregame run** and block
   publication, contradicting the module docstring and the design's resolved
   open issue #2. Fuzzing `fetch_outlier_feeds` over 143 nested payload shapes
   crashed on 24 before the fix, 0 after. Two parts:
   - `_index_matchup` now uses the module's own `_mapping()` guard (it was the only
     indexer that did not), so a truthy non-dict `teamComparison`/`overall` reads
     as absent instead of `AttributeError`.
   - indexing moved inside the guard, because `or []` does not protect against a
     non-iterable (an int/bool where `bets`, `opportunities`, `insights`, `splits`,
     `lastN` or the matchup stat rows belong raised `TypeError`). That feed records
     `INVALID`; the other four are unaffected, and in `_event_feed` one bad event no
     longer loses the others. Raw payload staging is unchanged.
   Tests: 9 new cases in `tests/test_nfl_outlier_feeds.py` (graceful degradation for
   `_mapping`-handled shapes, `INVALID` per feed for un-indexable ones, and
   `INCOMPLETE` when one of two events is un-indexable).

3. **Verification**: `pytest -m "not provider"` = **4001 passed, 6 skipped** (3992
   before the change, +9 new); `mypy outlier_scrapers outlier_nfl outlier_nba` =
   clean (198 files); `pyright --pythonpath .venv/bin/python` = **0 errors**,
   1 warning (optional `playwright` import in `login.py`); `ruff check` on the two
   changed files = only BLE001 on the `except Exception` fail-soft guards, matching
   the two the module already had. Provider-marked tests were NOT run (house rule:
   default offline).

4. **Sandbox note for the next cloud agent**: this container ships Python 3.13 with
   none of the project deps, and no `.venv`. Run `uv sync --frozen --python 3.11`
   first (then `uv pip install mypy pytest`). Without it: 83 pytest collection
   errors (missing `structlog`/`sqlalchemy`), `mypy` aborts on numpy 2.5 stubs
   needing py3.12+ against `python_version = "3.11"`, and `pyright` reports 103
   bogus `reportInvalidTypeForm` errors on `NDArray[np.float64]` aliases. All three
   are environment artifacts, **not** code regressions — every one disappears in
   the pinned 3.11 venv. Also note the system `ruff` here is 0.16.9, whose default
   rule set is far wider than the repo's `[tool.ruff]` (no `select`); repo-wide it
   reports 1024 findings, almost all from unselected rules.

5. **Observations left for a human (not changed)**:
   - `outlier_feeds.FEEDS` (line 33) is defined and never referenced anywhere —
     dead constant, or documentation that drifted from `fetch_outlier_feeds`.
   - Naming asymmetry in the same module: `raw` is keyed `"insights"` (so the bundle
     file is `raw/outlier_insights.json`) while `feeds` is keyed `"insight"`. Both
     are consistent internally; only confusing to read.
   - Carried forward unresolved from 2026-11-28: `slate_report._gate_failures` F4
     price bound is inclusive at -250 but exclusive at +150 (`slate_report.py:238`),
     and `cli.run_slate_cmd` tracebacks on a malformed `--date`.

6. **Next Steps**: nothing blocking. Still open from earlier sessions: doubleheader
   starter (#345), devig decimal/American split, slate date clock, spread pairing in
   `evidence.py` (#340), export flag (#334/#336/#344), bundle location (#338),
   roster registry / injury filter (#349, draft #330).

---
