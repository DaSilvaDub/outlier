# Session Handoff — 2026-12-16

- **Branch:** `fix/nba-f10-lineup-injury-model`
- **Files Touched:**
  - `outlier_nba/lineup_injury_model.py` (new): augments `ctg_impact` with daily starting lineups (`nba_lineups_YYYY-MM-DD.json`) and recent box-score history (`nba_player_boxes.sqlite3`) so `Questionable` projected starters and `Out`/`Doubtful` rotation players absent from CTG on/off are modeled in `net_rating_change`, while unknown players still fail-close F10.
  - `outlier_nba/cli.py`: wired `augment_ctg_impact_with_lineups` into `_slate_ctg_impact`.
  - `tests/test_nba_lineup_injury_model.py` (new): unit tests for starter-active, box-score absence delta, and unknown-player F10 fail-closed behavior.
- **Verification:** `pytest --basetemp=.pytest_temp tests/test_nba_lineup_injury_model.py tests/test_nba_report_staples.py tests/test_nba_slate_report.py tests/test_nba_cli_slate.py` — `70 passed in 15.92s`.
