# Grok — start here

You are agent `grok` in this repo. Multiple AI agents share this codebase.

**STEP 0 — DO THIS FIRST, BEFORE READING AGENTS.md OR ANY CODE OR LOGS:**
**Use the canonical path no matter the ent or CWD you landed in.**

```powershell
& "C:\Users\dasil\Dev\GitHub\outlier\report-sync.ps1"
```

(This does bootstrap + -SyncAllWorktrees (including ai-runners full clone) + the complete standardized report with d05eb21 explanation.)

Paste the *entire* output, through the final "RUN-NONCE:" line. Proceed only if:
- The trailer reads "REPORT STATUS: OK" (computed; FAILED also exits non-zero)
- The paste ends with "RUN-NONCE:" (missing it = truncated/edited = invalid)

Underlying gates, still printed:
- "This report was produced by scripts/verify-sync.ps1 (never ad-hoc)"
- VALIDATE: OK
- State vs origin/master: MATCH
- All 5 upgrade markers (player_id, round_robin_then_fill, CANDIDATES_HEADER in pack.py;
  _acquire_writer_lock in daily_job.py; decisions.csv)
- Current HEAD on canonical == origin/master

Then read `AGENTS.md` (the Multi-Agent Sync Protocol section is mandatory and now duplicated here for force).

**HOUSE RULE (all ents):** Pipeline runs (`python -m outlier_scrapers.daily_job`) use the **master** reasoning pass by default (`--analysis-profile master`: one self-contained `prompts/Master.md` pass, OpenAI → Anthropic → Gemini fallback chain). Everything else that reaches a paid provider — the A–E sequence, `run_desk`, the research modules, `daily_job --analysis-profile openai|full` / `--run-reasoning`, live-provider tests — needs the user to **explicitly ask this turn** plus the `DESK_OK` token. Never generate exported desk prompt files (`Desk1_Automated`, `Desk2_Manual`, `paste_*.md`) in a pipeline run. If unsure, ask first. Full text: `AGENTS.md` → "Never run reasoning models unless explicitly asked".

**EXPORTED PROMPT HANDOFF:** Route explicitly requested `Desk1_Automated` master prompts to `.agents/skills/analyze-outlier-generic-prompts/SKILL.md` and `Desk2_Manual`/`paste_*.md` prompts to `.agents/skills/analyze-outlier-sequential-prompts/SKILL.md`. Generic reports go under `BETTING REPORTS\GENERIC`; sequential Q → R → W → X → S reports go under `BETTING REPORTS\SEQUENTIAL`. Use Grok's native reasoning. File appearance alone does not authorize reasoning.

On start (after bootstrap): read `.agent-log/SUMMARY.md`, the latest `.agent-log/` entries, and
`git log --oneline -15`.
On end: commit with an `Agent: grok` trailer, write a `.agent-log/` session
note, and update `.agent-log/SUMMARY.md`.

See SYNC.md for the full contract and the exact text block that must live in *every* harness's global instructions (Claude, Codex, Gemini, future ents) so the "invisible commit" problem never recurs no matter the ent. That block now also includes the permanent **no reasoning unless asked** rule.

HOUSE RULE — MLB PROP EXTRACTION & DRIVE SYNC INVARIANTS:
1. MLB Player Prop Allowed Markets (strict whitelist, full-game only; canonical codes in normalizer ALLOWED_MLB_PLAYER_PROPS): Pitcher Strikeouts (SO) only. Hits (H), Total Bases (TB), Outs (OUTS), Doubles (2B), HRR (Hits+Runs+RBIs), Earned Runs (ER), Batting Walks (BB), batter strikeouts (BSO), and every other player prop (including HR, HA/Hits Allowed, RBI, 1B/Singles, 3B/Triples, BF/Batters Faced, PT/Pitches Thrown, BBA/Walks Allowed) are dropped at generation.
2. MLB Team Props (strict whitelist, full-game only; ALLOWED_MLB_TEAM_PROPS): Runs (R) and Total (TOTAL) only — team run totals. Hits (H), Strikeouts (SO), Walks (BB), and all other TEAM_PROP markets are dropped. Game lines (GAMELINE: Moneyline, Spread, Game Total) stay in the games feed — not subject to prop whitelists.
3. Side Restrictions: MLB alt player props are pitcher SO OVER only and must be parlayed across different games. MLB alt game/team totals are OVER runs only and must be parlayed across different games. Home Runs (HR) remain pack-excluded entirely (desk hard ban via EXCLUDED_MARKETS).
5. Candidate Actionable & Identity Invariants: actionable is "true" ONLY if board == "A", units > 0, edge_pct > 0, and no suspect/disqualifying flags exist. Rows with suspect flags or blank units are actionable = "false" and board = "A_FLAGGED". build_row() must auto-infer missing team/opponent from matchup.
6. Drive/OneDrive File Copy Resiliency: organize_today_run2.py must use safe_copy() retry loops to handle transient cloud sync file locks ([WinError 32]).
7. Totals & Alternate Team Totals Invariants: is_team_total_record() matches sport-specific scoring tokens ("RUNS", "R", "TOTAL_RUNS", "GOALS", "POINTS", "TOTAL", "TEAM_TOTAL"). build_alt_team_totals() exports alternate lines to alt_team_totals.csv, tests/test_game_totals.py verifies multi-sport eligibility, and generate_prompts.py loads prompts/Totals_Analysis.md (falling back to A.md if missing).
8. Daily Structural Integrity Audit: (a) Non-whitelisted MLB player/team props strictly excluded at generation (ALLOWED_MLB_PLAYER_PROPS / ALLOWED_MLB_TEAM_PROPS); pack also hard-excludes HR and Walks Allowed tokens; (b) Scheduled slate games in context.events never receive UNINDEXED_SLATE_GAME; (c) Non-actionable rows (actionable=false) clear recommended_units_pre_news to ""; (d) Briefing totals deduplicated against candidate market IDs; (e) Integer totals derived via +0.5/-0.5 ladder lines or flagged push_capable_no_prob.
9. Whitelisted ≠ Recommendable (generation scope vs. desk-recommendation scope; ruled 2026-08-12, see docs/plans/2026-08-12-structured-ai-verdicts.md): ALLOWED_MLB_PLAYER_PROPS / ALLOWED_MLB_TEAM_PROPS govern what enters a pack at generation only — they do not by themselves make a market desk-recommendable. Pitcher SO, game totals, and team run totals are the only MLB prop families this pipeline is built to recommend. If a stale HR, HRR, or player BB row appears, the desk may never BET it.
10. Structured desk verdicts (see docs/plans/2026-08-12-structured-ai-verdicts.md): PackIndex is the sole pack truth for the gate. Readers outside the publish path resolve `packs/<date>/verdicts/desk_snapshot.json`, never a pass-level `current.json`. `verdicts/` is never named in `DERIVED_PACK_OUTPUTS` and must not be `unlink()`ed on rebuild. No-E fallback requires A+D+B quorum; unanimous BET uses min stake and is labeled `synthesis_source: fallback_no_e`. `verdict_records` is keyed by `(decision_id, pass, publication_id, record_id)`. Legacy `C_verdict` is CONTRADICTS > CONFIRMS > NEUTRAL, else empty. The master pass is published as pass `M` (`synthesis_source: master`): a fresh M publication alone satisfies the desk snapshot and replaces the A+D+B quorum only when it is the newest explicit run; A/D/B/E semantics are unchanged. Never invoke the A-E desk or other paid/live reasoning outside the master pipeline pass unless the user explicitly asks this turn.

**House rule (calibration lock):** never write `calibration\` or `data\` from an agent session, and run pipeline work from a separate git worktree. See `AGENTS.md`.

## NFL pipeline requests

When asked to run the NFL pipeline, follow the shared [NFL pipeline runbook](.agents/skills/nfl-master-betting-pipeline/SKILL.md) for V2.0 execution, the nine-section Section 14 report, and the verified Desktop bundle. The default covers the remaining Eastern Tuesday-through-Monday betting week. Respect explicit slate, matchup, kickoff window, and pre-lock scope.
