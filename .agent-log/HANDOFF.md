# Session Handoff — 2026-12-15

1. **Last Commit SHA**: `e0193dc` on branch `feat/nba-ctg-player-props` (PR #534: https://github.com/DaSilvaDub/outlier/pull/534)
2. **Files Touched**:
   - `outlier_nba/player_props.py` (new): Negative Binomial / Poisson push-aware pricing of Outlier two-way player-prop quotes against `player_model` projections + markdown board renderer.
   - `outlier_nba/ingest/pregame_odds.py`: bumped `PLAYER_PROP` client timeout from `8s` (`max_retries=1`) to `15s` (`max_retries=2`) so events like `SAS@CLE` no longer time out.
   - `outlier_nba/cli.py` & `outlier_nba/slate_render.py`: wired `price_outlier_props` and `render_prop_board`.
   - `scripts/nba_shadow_daily.ps1`: added best-effort `Cleaning_Glass_Multi.py` player/on-off/lineup refresh for slate teams prior to `outlier_nba.cli run`.
   - `tests/test_nba_player_props.py` (new): unit tests (`2 passed`).
   - Also updated `~/.gemini/config/skills/nba-master-betting-pipeline/scripts/scheduled_slate_report.py` to render `Player Prop Value Board` and `Player projections` in `master_daily_report.md`.
3. **Next Steps**:
   - Merge PR #534 (`feat/nba-ctg-player-props` -> `master`).
   - User should run `python scrapers/cleaning_the_glass/ctg_manual_login.py` in `nba-props-pipeline` to refresh CTG cookies so `Cleaning_Glass_Multi.py` populates `PLAYERS_*.json` / `ONOFF_*.json` / `LINEUPS_*.json` and upgrades `player_model` from `logs (0/15)` to `ctg_ridge (15/15, 9/9)`.
