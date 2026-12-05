# NFL: shadow signal from the unwired Outlier feeds

Status: design approved 2026-11-29. Implementation tracked in the matching plan file.

## Goal

Make the NFL pipeline read the Outlier data it was ignoring (Popular, EV+, Arbitrage,
event Insights, event Matchup) and attach it to every best-bets candidate **without
changing a single pick**. The signal is recorded, not applied, so it can be calibrated
after the Upgrade B live trial and promoted by a recorded decision.

## Constraint that shapes everything

`docs/plans/2026-11-23-nfl-upgrade-b-live-trial.md` pre-registers Weeks 12-15 on the
current `best_bets` scoring (stop criteria, flat stakes, "Upgrade B as merged"). Review is
due after 2026-12-22. Any change to scoring mid-trial means later picks no longer test
the model that was registered. Hence **shadow only**.

Popular, EV+ and Arbitrage are live snapshots with no history, so they also cannot be
replayed as of an earlier time. They must read as missing in offline rebuilds, never as
guessed values.

## Invariant (enforced by a test)

For any slate, a candidate's `status`, pillar deltas, `TOTAL_CAP` result, VALIDATED
decision and stake are **identical** whether the feeds are present, absent or failed.
Shadow data lives only under `shadow.outlier_feeds` on each candidate and is excluded
from `PILLARS`, the caps, the VALIDATED rule and staking.

## Verified facts the design rests on (live, 2026-11-28/29)

- Join key: `outcomeId`. Every player-prop row in Popular (80/80), EV+ (331/331) and
  Arbitrage legs (20/20) matches a `playerProps` outcome. Event insights join on
  `marketOutcomeId` (1,069 of 1,082, 99%). The unmatched rows are game lines and team props.
- Insights: ~270 per event, single page, at most one per outcome. Fields include
  `text`, `hitRate` (0.67 to 1.00), `lastN` (booleans), `splits[].splitType`
  (`NONE`, `HOME`, `AWAY`, `TOP_STAT_RANKING`, `BOTTOM_STAT_RANKING`), `relevancy`
  (a constant 90 in the sample), `subjectType`. They are a curated set of hot trends,
  so they are selected on the outcome and overlap the L5/L10/season rates already used.
- Matchup: event-level `teamComparison.overall.{home,away}` with seven season stats
  (`points`, `passingYards`, `rushingYards`, `netYards`, `netTouchdowns`,
  `redzoneEff`, `thirdDownConv`), each with `num` and league `compRangeMin/Max/Avg`.
  It overlaps the existing play-by-play matchup pillar.
- EV+ called as the app does (`reqBooks=PS3838`, `weights=50`, `minBooks=1`, no
  `devigMethod`) returns every row with all seven devig methods, including non-positive EV.

## Components

1. **Capture (live runs only).** After the props fetch, the pipeline calls
   `fetch_popular_bets`, `fetch_positive_ev`, `fetch_arbitrage`, plus
   `fetch_event_insights` and `fetch_event_matchup` for each slate event. Each feed has
   its own try/except and an **optional** stage receipt (`required=False`), so a feed
   outage can never block publication. Raw payloads are staged in the run bundle as
   `raw/outlier_<feed>.json`. Offline fixtures and rebuilds have no feeds, so the shadow
   reads `MISSING`.
2. **Join and features.** Feed rows join to candidates on `outcomeId` and record the
   pick's own side only:
   - Popular: unique users, picks added, picks viewed, rank in the list.
   - EV+: per-method EV and Kelly, Outlier's fair odds, vig, reference books.
   - Arbitrage: guaranteed-return percent when the outcome is in a live arb.
   - Insight: text, hit rate, `lastN` length, split type.
   - Matchup: the team's and opponent's seven season stats and where each sits in the
     league range (from `compRangeMin/Max`); no pick-specific score.
3. **Hypothetical delta (`shadow_version: 1`).** One transparent rule only: `+MOVE_DELTA`
   (0.01) when Outlier's `SHIN` EV on the pick's outcome is at least 1%. Every other feed
   records features and no delta. The features are the deliverable; the delta is a
   placeholder for calibration to replace.
4. **Replay.** `TraceInputs` gains an optional `outlier_feeds` field, stored in the
   `nfl_best_bets_inputs.json.gz` capture. The schema stays 1 and older captures load as
   `None`, so existing gate backtests keep working and new ones can compute the shadow.
5. **Audit.** The best-bets audit block gains per-feed join counts (joined versus
   unjoined), so a silent join failure shows up.
6. **Not touched.** Markdown cards, existing receipts, the publication gate, gate config,
   the trial config and `calibration\` / `data\`.

## Tests

- Invariance: identical picks, statuses, deltas and stakes with feeds present, absent
  and failed.
- Join and feature unit tests per feed, including a missing or unmatched row.
- A failing feed leaves publication and required receipts unchanged.
- Capture round-trip, including loading an older capture without the field.
- Offline and rebuild runs read `MISSING`.

## Risks

- Double counting: insights and matchup overlap signals already in the model. Shadow
  recording makes the overlap measurable before anything is applied.
- Selection bias: insights are curated high-hit-rate trends; their `hitRate` is not an
  unbiased estimate. Treat it as a feature, not a probability.
- Extra requests per run: two per slate event plus three league-level calls. Failures are
  isolated and optional.

## Open issues found while planning (resolve before implementing)

1. **RESOLVED (implemented): rebuilds simply skip capture.** `rebuild_compare` compares
   only specific pick fields (verdict, probability, pillar statuses), so a `shadow` key on
   picks does not disturb it, and capture runs only when `ctx.mode == "live"` with no pinned
   inputs, so rebuilds and fixtures read `MISSING` and the original rule stands. The text
   below is the analysis that was superseded.

   **Rebuild and replay break the "offline reads MISSING" rule.** `outlier_nfl/rebuild.py`
   replays an archived slate through `ArchivedOutlierClient`, which serves the bundle's
   `raw/*.json` files, then compares the rebuilt card with the original. A live card with
   shadow data would differ from a rebuild that sees no feeds. Fix: stage the feeds as
   `raw/outlier_<feed>.json`, make `ArchivedOutlierClient` serve them, and have the
   pipeline's rebuild path read them from there. Component 1 above ("rebuilds read
   `MISSING`") is superseded by this.
2. **Existing tests use a bare `MagicMock()` client** (`tests/test_nfl_pipeline.py`), so
   every new `fetch_*` call returns a `MagicMock`. Capture must treat any non-dict payload
   as a failed optional feed rather than crash.
3. **Tests that pin bundle contents** (`tests/test_nfl_rebuild.py`,
   `tests/test_nfl_pipeline_archive.py`, `tests/test_nfl_publication.py`) must be re-run
   after adding raw files and a new capture key.
4. **Where the code attaches:** `NflPipeline.run` after the props fetch (live branch,
   `outlier_nfl/pipeline.py` around lines 330-345); `TraceInputs` and `trace_prop` /
   `_audit` in `outlier_nfl/best_bets.py`; `save_trace_inputs` fields in
   `outlier_nfl/trace_capture.py`; `receipt(..., required=False)` in
   `outlier_nfl/stage_receipts.py`.

## Out of scope

Applying any shadow delta, Boosts and Middle Bets (empty shapes), injuries and market
detail (`evOutcomes`, line history), and NBA and NCAAF. Promotion to an applied gate is a
separate PR with calibration evidence, after the 2026-12-22 review.

## Process

Branch `claude/nfl-outlier-feeds-shadow`, stacked on the fetchers in PR #430. A short note
is added to the trial doc that a shadow field exists and that no stop criterion changed.
