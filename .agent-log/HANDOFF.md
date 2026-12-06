# NBA player projection handoff

Implementation commit d3c2498accd92b6fb0aba399c5c7834adc172b96.

Changed NBA slate reporting, ESPN player history, CTG view ingestion, and focused tests. See docs/nba/ctg-views.md for rollout.

After merge, backfill the scheduler's ESPN cache and refresh the CTG lineup export to populate current lineup coverage. The model stays in research mode.
