# Session Handoff — 2026-12-16 (scheduled daily debug review)

1. **Last Commit SHA**: `ebed1e5` on branch `claude/inspiring-fermat-whglc2`
   (PR #537: https://github.com/DaSilvaDub/outlier/pull/537)
2. **Files Touched**:
   - `outlier_nba/cli.py`: extracted `_slate_player_report(result, cache_dir, price_audit)`.
     `run_slate_cmd` had priced the prop board inside the same `try` as
     `build_player_report`, so any exception from the new shadow-stage
     `price_outlier_props` discarded good projections
     (`{"status": "unavailable", "rows": []}`) and the slate report lost both the
     `Player projections` section and the prop board. The two stages now fail
     independently.
   - `tests/test_nba_player_props.py`: 2 regression tests (pricing failure keeps
     projections and records `prop_board.status == "unavailable"`; a projection
     failure still reports cleanly). `4 passed`.
3. **Open items / next steps** (none fixed — each needs an owner decision):
   - **RED on master**: `tests/test_nba_pricing.py::test_committed_config_is_valid_and_all_shadow`
     fails as of `94d07ed`. That commit set all seven team families in
     `config/nba_promotion.json` to `status: promoted`, `model_weight: 0.175`
     with the new `"manual_override": true`. The test asserts the committed config
     is fail-closed (all shadow, weight 0) — the documented invariant in
     `outlier_nba/track/promotion.py`. Decide which side is authoritative:
     return the config to shadow (`promotion.set_manual_override(False)`) or
     retire/rewrite the invariant test. Do **not** silently relax the test.
     Side effect worth knowing: with `weight > 0`,
     `blend.final_probability` now returns `None` + `MISSING_MODEL_PROB` for rows
     the model could not price, where weight 0 fell back to the market probability.
     Only `outlier_nba/team_run.py:491` consumes `model_weight`, so SHADOW rows
     (units 0) are affected, not `slate_report` unit sizing.
   - `promotion.set_manual_override()` has no caller, CLI subcommand or test in the
     repo, so turning the override back off currently needs a hand-run Python call.
   - **PRA variance**: `player_props._player_stat` builds the PRA moments by summing
     the PTS/REB/AST variances, i.e. assuming zero covariance. Those are positively
     correlated, so PRA variance is understated and PRA `model_p` is overconfident
     in both tails — it manufactures edge on PRA props. Needs a covariance estimate.
   - **`qtr_kelly` is constant**: in `player_props.price_outlier_props`, every row that
     clears the hurdles (EV >= 5%, odds in [-250, +150]) prices quarter Kelly above the
     `min(0.50, ...)` cap, so `qtr_kelly` is always exactly `0.50` for a qualified row and
     the 0.25-step ladder is unreachable. Nothing in the repo renders the field either
     (`render_prop_board` has no stake column).
   - **`make typecheck` is broken**: `python_version = "3.11"` in `pyproject.toml` plus
     numpy >= 2.5 (unpinned, `numpy>=1.26`) makes mypy abort on
     `numpy/__init__.pyi:737: Type statement is only supported in Python 3.12 and greater`
     before checking anything. `--python-version 3.12` type-checks all three packages
     clean. Fixing it means changing a declared dependency or the checked Python
     version, so it is left for the owner.
4. **Sandbox notes**: no `pwsh`, so STEP 0 was the five AGENTS.md marker greps (all
   present). Installed into the container only (not into the repo) so the suite could
   run: `structlog`, `SQLAlchemy`, `tzdata`, `openai`, `anthropic`, `google-genai`, `ruff`.
   No pipeline, desk or live-provider run was made.
