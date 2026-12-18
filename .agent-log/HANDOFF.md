# Session Handoff — 2026-12-16

- **Branch:** `feat/nba-f7-f8-rest-anchored`
- **Files Touched:**
  - `outlier_nba/team_run.py`: added `team_rest_days` and `rest_efficiency_delta` (`-1.2` B2B, `+0.3` >=3 rest days) plus `home_off_delta`/`away_off_delta` (non-cancelling offensive/total efficiency deltas) in `event_draws`.
  - `outlier_nba/slate_report.py`: `_ctg_team_adjustments` now emits `off_delta` (`0.45 * net_rating_change` when negative, capped at `-3.5`) so missing key players lower the projected game total; added `SlateConfig.gate_on_anchored: bool = False` (opt-in anchored EV gating, kept `False` by default per `docs/nba/phase2-market-backtest.md`) and `SlateConfig.apply_rest: bool = False` (enabled in live `cli.py`).
  - `outlier_nba/cli.py`: enabled `apply_rest=True` in `run_slate_cmd`.
  - `tests/test_nba_f7_f8_rest_anchored.py` (new): 3 unit tests for rest/B2B, offensive total deltas, and `gate_on_anchored`.
- **Verification:** `pytest --basetemp=.pytest_temp tests/test_nba_f7_f8_rest_anchored.py tests/test_nba_lineup_injury_model.py tests/test_nba_report_staples.py tests/test_nba_slate_report.py tests/test_nba_cli_slate.py` — `73 passed in 15.10s`.
