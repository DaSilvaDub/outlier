# NBA pregame odds

The NBA slate report reads the dated ESPN scoreboard for schedule and venue, then
checks the authenticated Outlier feed before refreshing ratings or collecting injury
details. Outlier's schedule must match the away team, home team, and tip. One book
must supply both sides of the primary full-game spread, total, and moneyline.
When Outlier lacks a complete board, the report uses the ESPN game prices for
that matchup. ESPN's injury feed is separate. An unavailable feed blocks selection.

The price capture writes `market_prices_<date>_<time>UTC.json` to the slate report
output folder. It includes the selected source, capture clock, and available event,
market, and book identifiers. Full-game Outlier player-prop price pairs are
available in the same receipt for downstream research. A feed capture time says
when Outlier served the prices. Bookmaker quote times are stored only if the feed
supplies them.

Run the report with `python -m outlier_nba.cli slate --date YYYY-MM-DD`. This report
does not require The Odds API. The separately maintained prop publication has its
own source and wagering verification. The scheduled team baseline now runs
before the external prop refresh so a prop provider outage cannot suppress it.
