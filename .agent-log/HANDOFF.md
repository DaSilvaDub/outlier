# Handoff Summary

- **Last Commit SHA**: `918978b` (PR: https://github.com/DaSilvaDub/outlier/pull/483)
- **Branch / Worktree**: `feat/player-usage-surge-scanner` (`C:\Users\dasil\.gemini\worktrees\player-usage-surge-scanner`)
- **Files Touched**:
  - `outlier_nfl/usage.py`: Added rolling 3-game (`RECENT_WINDOW = 3`) usage/production fields on `PlayerUsage`, `scan_usage_surges()`, and `usage_surge_signals()` (`USAGE_SURGE` OVER signals joined with Outlier prop lines/hit rates, `volume_adjustment=0.0`).
  - `outlier_nfl/pipeline.py`: Wired `scan_usage_surges` and `usage_surge_signals` into `nfl_player_usage` stage and `matchup_scripts` (surfaced in `master_reports.py` Section 4).
  - `outlier_nba/surge_scanner.py`: New L3 usage & production surge scanner (`scan_player_surges`, `render_l3_surges`) supporting both raw Outlier `playerProps` and `pregame_odds` `price_audit` (`PLAYER_PROP.price_pairs`).
  - `outlier_nba/player_model.py` & `outlier_nba/cli.py`: Integrated `l3_surges` into `project()`, `build_player_report()`, `render_players()`, and `cli.py` (`outlier_props=price_audit`).
  - `tests/test_usage_surge_scanner.py`: Added offline unit tests for both NFL and NBA scanners.
- **Next Steps**:
  - Review and merge PR #483 into `master`, then run `report-sync.ps1` in canonical.
