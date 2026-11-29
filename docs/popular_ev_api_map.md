# Outlier "Popular" and "EV+" — API Map

Recon captured 2026-11-28 from a signed-in `app.outlier.bet` session (Claude in
Chrome). Method: read the page's own `fetch` resource-timing entries, then
wrapped `window.fetch` in the page to record **response shapes only** (key names
and types, no bearer token read, no raw payload stored). Shapes below are from
live responses; nothing here was copied from `discover.py`'s guessed paths.

Companion to `docs/games_section_api_map.md` (Games, Props, Insights).

All endpoints use base `https://api.outlier.bet` and the same
`Authorization: Bearer <token>` as `OutlierApiClient`. No auth change needed.

## 1. Endpoint inventory

| Tab | App route | API endpoint | Params | In repo today? |
|---|---|---|---|---|
| Popular | `/{L}/trending/picks` | `GET /sportsdata/leagues/{L}/popularBets` | none observed | No |
| EV+ | `/pro/ev` | `GET /sportsdata/marketOpportunities/positiveEV` | `reqBooks`, `weights`, `minBooks`, `devigMethod` | No |
| (support) | — | `GET /sportsdata/leagues/{L}/entities` | none | No (rosters + team metadata, used by Popular page) |
| (support) | — | `GET /sportsdata/leagueConfig`, `/sportsdata/teamMetadata` | none | No |

Notes:
- `/{L}/popular` redirects to the EV+ page; the real Popular route is
  `/{L}/trending/picks`.
- The EV+ endpoint has **no league in its path**. One call returned 828
  opportunities across leagues (first item was `SOCCER`). There is **no**
  server-side league filter (verified, section 5); filter client-side.
- Boosts, Arbitrage and Middle Bets were probed afterwards; see section 7.

## 2. `popularBets` response

```
{ etag, content: { leagueId, lastUpdated, bets[] } }
bets[]:
  uniqueUsers                # number, distinct users who acted on the bet
  activityCounts             # { PICK_ADDED, PICK_VIEWED }  (other keys unverified)
  leagueId, eventId, marketId, outcomeId
  marketType, propType, proposition, marketLabel, outcomeLabel, lineLabel?
  includeOvertime, position, line
  teamId, oppTeamId, playerId?      # playerId key present on the NCAAFB item shape
  books[], bookOdds{BOOK:{odds,decimal,fraction,identifier}}, bestOdds
  stats                             # same split block as playerProps
```

Observed 2026-11-28: NFL 100 bets, NCAAFB 8 bets, MLB 0 (offseason).
The row grain matches `playerProps` (`outcomeId` joins directly). The only
new signal is the crowd-activity pair `uniqueUsers` and `activityCounts`.

## 3. `positiveEV` response

```
{ opportunities[] }
opportunities[]:
  outcomeId, eventId, marketId, leagueId, competitionId, sport, event
  proposition, marketType, propType, marketLabel, outcomeLabel, lineLabel, position
  books{ BOOK: { american, decimal, fraction, state, book{ bookId, bookEventId, bookMarketId, bookOutcomeId } } }
  odds, allOdds, balancingOutcomesMetadata
  vig, width
  deVigOdds                 # { american, decimal, fraction }  (fair price)
  calculatedEV{ MULTIPLICATIVE: { noVigOdds, ev, kelly } }   # keyed by devig method
  devigOddsStatistics{ books[], normalizedWeights[], weightedStandardDev, weightedCoefficientOfVariation }
```

`calculatedEV` is keyed by devig method. Without `devigMethod` all seven keys
come back for every row; with one, only that key and only rows at or above +1%
EV (full list and caveats in section 5).

## 4. Corrections to earlier assumptions

- `docs/games_section_api_map.md` says EV is reachable only through market
  detail `evOutcomes`. There is a dedicated cross-market EV feed
  (`positiveEV`) that returns pre-computed fair odds, EV and Kelly.
- The 2026-09-05 cfb-analytics probe recorded NCAAFB player props as
  unoffered. `popularBets` for NCAAFB returned 8 bets with a `playerId` key on
  the item shape, so at least some player-level NCAAFB markets exist. cfb-analytics
  R2 §54 still excludes player props by policy; re-verify the probe live.

## 5. Verified through `OutlierApiClient` (2026-11-28, read-only, counts only)

Both endpoints answer 200 through the repo client using the saved session
(gzip handled, no auth change). Findings:

- **No server-side league filter on `positiveEV`.** `league`, `leagueId`,
  `leagues` and `leagueIds` were all ignored: the league mix was unchanged
  (about 1,500 rows: SOCCER 588, NFL 588, NHL ~130, NCAAMB ~120, NCAAFB 43,
  NBA 31) and an unknown control param behaved identically. Counts drift by a few
  rows between calls because the feed is live. Filter client-side.
  The app's own Leagues filter does the same: in a browser test, selecting NFL in the
  EV+ page's Leagues control moved the results counter from 649/678 to 435/678 with
  no new `positiveEV` request (the request count stayed at 1). The page fetches once
  with only `reqBooks`, `weights`, `minBooks` and `devigMethod`, then narrows the rows
  in the browser. Only the Leagues filter was tested this way; the other filter chips
  (Minimum Kelly, Vig, Max Width, Bet Types, Date Range, Books) most likely behave the
  same but were not individually checked.
- **`devigMethod` values.** Seven keys appear in `calculatedEV` and all seven work as
  the param: `MULTIPLICATIVE`, `ADDITIVE`, `POWER`, `SHIN`, `PROBIT`, `WORSTCASE`,
  `AVERAGE` (case-insensitive). With a method the response keeps only that key and
  only rows at or above **+1% EV** (min ev was exactly 0.0100 for every method).
  Without it, all rows come back including non-positive EV (for example 543 of 1,502 are
  non-positive under `MULTIPLICATIVE`). An unknown value (`WORST_CASE`, `LOGARITHMIC`,
  `BOGUS`) returns **HTTP 502**, which `OutlierApiClient` retries up to 5 times.
- **`PROBIT` is an outlier.** 1,171 rows pass the 1% bar versus 521 to 795 for the
  others, with a max EV of 141%. Treat it as suspect until compared against settled
  results.
- **Required params.** No params and `reqBooks`-only both work. `weights`/`minBooks`
  without `reqBooks` returns 400, an unknown book id returns 400, `weights=0` returns
  400, and `weights=100` behaves the same as `50` (weights are normalized).
  `minBooks=3` changed the row count by only a few rows in the unfiltered mode.
- **Multiple reference books.** `reqBooks=A,B&weights=50,50` is accepted (comma lists,
  one weight per book); a weight-count mismatch returns 400 and repeated params
  returns an empty list. Not confirmed: the one multi-book test (`PS3838,NOVIG`)
  returned zero rows whose devig statistics used both books, so that blending is
  unproven.
- **`popularBets` is capped.** NFL returned exactly 100 distinct outcomes ordered by
  `uniqueUsers` (34 to 161) with no page token or `_page` block, and `limit=500` and
  `pageSize=500` were ignored. NCAAFB returned 8 and NBA 0 under the same calls, so the
  cap is real only for busy leagues. Treat 100 as top-N, not the full set.
  Response keys are `etag` plus `content{bets, lastUpdated, leagueId}`; `etag` was not
  tested for conditional requests.

## 6. Still unverified

- Other reference books than `PS3838` (only `BOGUSBOOK` → 400 was tested).
- Which `state` values besides `PREMATCH` appear, and whether live rows are included.
- `etag` / `If-None-Match` support.
- The response shapes of Boosts (`promos`) and Middle Bets (`middleBets`): both returned
  empty lists when probed (section 7).

## 7. Boosts, Arbitrage, Middle Bets (probed 2026-11-28)

Routes come from the app's sidebar links: `/pro/boosts`, `/pro/arbitrage`,
`/pro/middle-bets`. Endpoints were read from each page's own fetch calls, then called
read-only through `OutlierApiClient` (200s, same auth, no league in any path).

| Tab | App route | API endpoint | Params the app sends | Rows when probed |
|---|---|---|---|---|
| Boosts | `/pro/boosts` | `GET /sportsdata/promos` | `promoType=BOOST` | 0 |
| Arbitrage | `/pro/arbitrage` | `GET /sportsdata/marketOpportunities/arbitrage` | none | 16 |
| Middle Bets | `/pro/middle-bets` | `GET /sportsdata/marketOpportunities/middleBets` | none | 0 |

**Arbitrage** returns `{ opportunities[] }`, all leagues in one list (NFL 8, NBA 5, SOCCER 2,
NHL 1; GAMELINE 1, TEAM_PROP 3, PLAYER_PROP 11, GAME_PROP 1). `league`, `leagueId` and an
unknown control param all returned the same 16 rows, so there is no server-side league
filter here either. Row shape:

```
opportunities[]:
  id, percent                         # percent = guaranteed return
  leagueId, sport, eventId, marketId
  event{ eventId, scheduledTime, home{teamId,name,alias,market}, away{...}, year, neutralSite, timezone }
  proposition, marketType, propType, marketLabel
  bets[2]:                            # the two legs
    outcomeId, outcomeLabel, lineLabel, position
    odds{ american, decimal, fraction }
    stake, profit, roundStake, roundProfit
    books{ BOOK: {...} }              # book the leg is placed at
    summaryStat{ playerSummaryStat }
```

The page also fetches `/sportsdata/events/{eventId}` once per opportunity, but each
row already embeds `event`, so those calls look redundant for a client.

Client support: `OutlierApiClient.fetch_arbitrage(league=None)` and
`OutlierNflApiClient.fetch_arbitrage(league="NFL")` return this payload, applying the
league filter after the fetch (pass `league=None` on the NFL client to keep all
leagues). Boosts and Middle Bets have no fetchers yet because their row shapes are unknown.

**Boosts** (`promos`) and **Middle Bets** returned `{ "promos": [] }` and
`{ "opportunities": [] }`, so their row shapes are **unknown**. This may be a quiet slate
rather than a permanent state; re-probe when the app's Boosts or Middle Bets page shows
rows. `promos` also answered 200 with an empty list for `promoType=boost`, `BOGUS`,
`FREE_BET`, `PROMO` and no param at all, so `promoType` is either ignored or only filters
rows that exist today. Do not treat `BOOST` as the only valid value.
