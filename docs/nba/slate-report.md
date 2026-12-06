# `slate`: today's NBA report from the team model

```powershell
python -m outlier_nba.cli slate [--date YYYY-MM-DD] [--draws 50000] [--no-refresh]
                                [--store PATH] [--cache-dir PATH] [--out-dir PATH]
```

Simulates every game on the slate (default 50,000 draws each), prices the quoted DraftKings
lines, runs twelve gates, sizes survivors by quarter-Kelly under the caps, and writes a
nine-section report. No Outlier call, no reasoning model, no desk.

## What it is, and is not

- **SHADOW / UNPROMOTED.** The team model lost to the closing market out of sample
  ([phase2-market-backtest.md](phase2-market-backtest.md)). Every EV is model-only and is shown
  beside a *market-anchored* EV (model at 17.5% weight, the weight fitted on earlier seasons).
  "Pass" is a normal verdict.
- **Single book, untimestamped.** Lines come from ESPN's public scoreboard (DraftKings). They are
  not a verified consensus; re-check prices before betting. Team totals, player props and alt
  ladders are not available from this source, and player props are not modeled at all.
- **Possession counts, not possessions.** The sim draws possessions and per-100 efficiency with
  noise fitted to real margins and totals; it does not play out each possession.
- **Injuries are a filter, not an input.** A blocking listing (Out/Doubtful/Questionable/Day-To-Day)
  dated within 48 h on either team rejects the game only when the player is important: Outlier's
  `priority` is 1 or 2 (stars and key rotation), or the listing has no priority. Depth players
  (priority 3) do not block. A team Outlier cannot answer for keeps ESPN's unranked listings, which
  block as before; an empty injury feed rejects everything. `SlateConfig.max_blocking_priority=None`
  restores the old any-listing rule. The per-team Outlier answer is saved as
  `outlier_injuries_<day>_<HHMM>ET.json`.

## Gates

F1 pre-tip (10 min buffer) · F2 results fresh (≤7 days, enforced by `compute_team_state`) ·
F3 teams resolved and neutral-site flag known · F4 −250 ≤ price < +150 · F5 probabilities available ·
F6 EV ≥ 2% and quarter-Kelly ≥ 0.5u · F7 EV ≤ 10% (larger is treated as model error) ·
F8 |model − devigged market| ≤ 7 points · F9 EV still positive after a 0.75-point adverse shift ·
F10 no fresh injury news on an important (priority ≤2) or unranked player, and a usable feed · F11 overround 1.00–1.10 ·
F12 caps 1.0u/bet, 1.5u/game, 3.0u/day, one exposure per side per game, never both sides.

These are this command's gates, not a house standard; thresholds live in `SlateConfig`.

## Files and locations

Outputs are written per run (`NBA_Master_Report_<day>_<HHMM>ET.md`, `nba_master_<day>_<HHMM>ET.json`,
and the raw `espn_*` payloads) so a later run never replaces the only record of what was quoted.
Defaults live under `~/outlier_nba_data/{reports,store,cache}` (override `OUTLIER_NBA_DATA_DIR`);
locations inside the repo or temp are refused. `backfill` and `ratings` default to different
locations, so pass the same `--store` and `--cache-dir` to all three if they should share one.

Exit codes: 0 ok (including "no games today"), 2 refused location, 3 team state unavailable
(stale or missing store: run `backfill`), 4 ESPN feed blocked.

## CTG on/off injury impact (shadow)

`slate` also writes `ctg_onoff_impact_<day>_<HHMM>ET.json`: for each slate team, the expected change in
team net rating (points per 100 possessions) from its *fresh* absences, built from the hub's
`ONOFF_<date>.json` (`outlier_nba/ingest/ctg_onoff.py`, read-only). Each player's on/off `Diff #` is
shrunk by minutes (`m / (m + 500)`), scaled by his share of team minutes and weighted by status
(Out 1.0, Doubtful 0.75, Questionable and Day-To-Day 0.5). A team with no valid file, or with a file
scraped from another team's page, gets `null` and a reason, never a guess. **It changes no bet.**
It is unvalidated: no absence history exists locally to backtest it.

The same receipt carries `usage_shift` per team when the hub's `PLAYERS_<date>.json`
(`outlier_nba/ingest/ctg_players.py`) is valid: the team possession share freed by fresh absences
(usage x minutes per game / 48, weighted by status) and the top three absorbers. Active players are
assumed to absorb it in proportion to the share they already use, which is an assumption, not a
fitted effect. `null` when there is no valid players file, or every absence is missing from it.

The on/off diff is shrunk toward last season's when the hub holds `SEASON2025_ONOFF_<date>.json`
(`nba-props-pipeline`'s `--season 2025`): `(m * diff + 500 * prior_mean) / (m + 500)`, where
`prior_mean` is last season's diff shrunk by its own minutes. A player with no prior row keeps the
old shrink toward zero. The receipt names `prior_file` per team (`null` when none was usable).

## ESPN player box store (feeds the injury backtest)

```powershell
python -m outlier_nba.cli player-boxes [--season 2026-27] [--limit N] [--cache-dir PATH] [--db PATH]
```

The team store keeps only each team's line, so a backtest of the CTG on/off signal had no record of
who was missing from a game. `player-boxes` keeps every player's line, including players listed as
did-not-play, in `<data dir>/store/nba_player_boxes.sqlite3` (table `player_games`, one row per
game and player: minutes, points, shooting splits, rebounds, assists, +/-, `starter`, `played`,
ESPN's `reason`).

- With `--season` it first caches any missing scoreboard day before today (ET), then fetches
  each final game without a player box: one ESPN `summary` request each, throttled. Cached boxes are skipped, so
  a rerun resumes. A 403/429 stops the run (exit 4) and keeps what was fetched. A 404 is cached as
  "no box score" and listed under `empty_boxes`.
- The store is upserted, never rebuilt, and does not touch `nba_games.sqlite3`.
- **A did-not-play row means "was not used", not "was hurt".** In the 2026-27 pull, 111 of 1,384
  did-not-play rows carry a specific reason (`RIGHT ANKLE SPRAIN`, `ILLNESS`, ...); the other 1,273
  say `COACH'S DECISION`, which covers rest, injury and healthy scratches alike. The backtest must
  treat absence as "a rotation player did not play" and use the reason only as a partial label.
  Four rows are marked played but have no minutes and 0 points; ESPN left the minutes blank.
- Earlier seasons are not fetched by default; pass `--season` for each one wanted. Each season is
  roughly 1,300 requests.

## CTG on/off backtest (is the injury signal real?)

```powershell
python -m outlier_nba.cli onoff-backtest --season 2026-27 --diff-source prior
```

Needs the player box store (`player-boxes --season 2026-27`) and the hub's `SEASON2025_ONOFF_*`
files. Read-only; it changes no pick. For each game it rebuilds, from earlier games only, who was
absent (a rotation player, at least 20% of a game's minutes, who played one of the team's last 3
games and has no minutes tonight), sums `-on/off diff x minute share`, and regresses the home
margin on a shrunk team-rating baseline plus that signal. A calibrated signal has slope near 1.

- `--diff-source prior` (default) uses last season's table, so no game leaks into its own signal.
- `--diff-source snapshot` uses today's table, which already contains the tested games. It is an
  optimistic upper bound (`"leaky": true`); do not treat it as evidence.
- A separate fit adds minutes lost as a control, to show whether the CTG diff adds anything beyond
  "a rotation player sat".
