# CTG player and lineup inputs

The slate reads cached exports under `NBA_ROOT` in
`Current_Matchups/CLEANING_THE_GLASS/<TEAM>/CLEANINGdaGLASS` or
`TEAMS/<TEAM>/CLEANINGdaGLASS`. The reader never opens cookies, contacts CTG
or writes to the hub. See [source permissions](data-sources.md#6-cleaning-the-glass).

| Current-season file | Regular-season tables |
| --- | --- |
| `PLAYERS_MM_DD_YYYY.json` | Offensive overview, overall shooting, shot frequency, accuracy, foul drawing, defense and rebounding |
| `ONOFF_MM_DD_YYYY.json` | Four factors and both sides of shooting frequency, accuracy, halfcourt and putbacks, transition |
| `LINEUPS_MM_DD_YYYY.json` | The same nine contexts for five-player groups |

The importer keeps raw metrics in displayed units and excludes percentile columns.
On/off values are differences. Lineup values are absolute rates weighted by each
group's possessions with the player on the floor. They describe historical units,
without assuming those five players will start. Ambiguous abbreviated names do
not receive lineup credit. A missing table stays missing.

## Refreshing exports

The upstream operator can refresh the three pages from the **nba-props-pipeline**
checkout with its established subscriber session and authorized environment.
The following command uses the current season and stops on stale cookies.

```powershell
python scrapers/cleaning_the_glass/Cleaning_Glass_Multi.py ALL --pages players,onoff,lineups --season-scope regular_season --no-player-logs --cookies-only --headless
```

For a lineup-only refresh, use `--pages lineups`. The exporter accepts a
comma-separated team list in place of `ALL`. Omit `--season` because that
switch writes historical files with a separate prefix. Confirm that the
exporter's hub matches the reader's `NBA_ROOT`. From Outlier, check coverage
before running the slate.

```powershell
python -c "from datetime import datetime; from outlier_nba.ingest.ctg import ET; from outlier_nba.ingest.ctg_hub import nba_root; from outlier_nba.ingest.ctg_views import load_profiles; profiles = load_profiles(nba_root(), datetime.now(ET).date()); print([(team, len(rows), sum(len(p.views)==15 for p in rows.values()), sum(len(p.lineups)==9 for p in rows.values())) for team, rows in profiles.items()])"
```

Each tuple gives team, roster size, players with all 15 individual and on/off
views, and players with all nine lineup views. Check missing teams and low
coverage against the exporter's empty tabs and source URLs. A preview redirect
to Toronto (`/stats/team/28/`) invalidates that table for any other team.
Renaming files cannot repair it.

Snapshots expire after seven days. The reader checks the season, filename date,
capture time in Eastern time, team ID, page and row provenance. Historical
slates default to midnight ET. A caller replaying a known pregame snapshot can
supply an aware `as_of` timestamp. Duplicate normalized names are excluded from
the affected table. The six individual and nine on/off views remain available
when no current lineup export qualifies.

## ESPN player history

Run the one-time backfill against the slate's ESPN cache after deploying this
change. It upgrades existing team-only summaries and resumes on rerun.

```powershell
python -m outlier_nba.ingest.player_logs --date YYYY-MM-DD --lookback-days 120
```

Use the slate's `--cache-dir` if the scheduler uses a custom location. Routine
ESPN refreshes retain player boxes for newly cached games. The slate reads
only final games before the slate date and reports moments conditional on
playing. Player moments are research output.
