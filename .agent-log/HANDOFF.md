# Handoff Summary

- **Last Commit SHA**: `17b5ba0` (branch `fix/nfl-alt-floors-gates`, PR: https://github.com/DaSilvaDub/outlier/pull/478)
- **Files Touched**:
  - `outlier_nfl/alt_floors.py`
  - `outlier_nfl/pipeline.py`
  - `tests/test_nfl_alt_floors.py`
- **What Was Done**:
  - Removed the unconditional `publication_inventory_reason="V2_FLOOR_EDGE_NOT_VERIFIED"` override for live runs in `outlier_nfl/pipeline.py`.
  - Added `THESCOREBET` and `BETRIVERS` to `RETAIL_PREFERRED` in `outlier_nfl/alt_floors.py`.
  - Lowered `DEFAULT_MIN_LINES` (`PASS_YDS`: `124.5`, `RUSH_YDS`: `19.5`, `REC_YDS`: `19.5`) in `outlier_nfl/alt_floors.py` so retail floor ladders below `34.5` (e.g., for `35.5`–`39.5` consensus players) are evaluated.
  - Added unit tests in `tests/test_nfl_alt_floors.py` (`142 passed` across `test_nfl_alt_floors.py` and `test_nfl_best_bets.py`) and verified a dry-run on `2026-12-06` props (`0` -> `9` ranked Top 9 floors).
- **Next Steps**:
  - Review and merge PR #478 (`https://github.com/DaSilvaDub/outlier/pull/478`) into `master`.
