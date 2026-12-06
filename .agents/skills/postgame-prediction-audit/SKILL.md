---
name: postgame-prediction-audit
description: >-
  Audits and evaluates sports predictions, game scripts, and betting models against
  actual final game results and box scores using an 8-step objective rubric that
  separates outcome luck from reasoning quality.
---

# Postgame Prediction Audit Skill

Use this skill whenever tasked with evaluating, reconciling, or auditing a pre-game sports analysis, betting card, game script, or model prediction against actual game outcomes.

Do not judge an analysis solely by whether the predicted winner or side won. Rigorously evaluate the quality of the underlying reasoning, assumptions, statistics, and predicted game dynamics.

---

## 8-Step Audit Workflow

### Step 1: Extract Original Claims
Identify the core predictions and assumptions in the pre-game analysis without inventing unstated claims:
- Predicted winner, point spread, and game total
- Expected player/team performances (yardage, strikeouts, usage)
- Tactical and strategic expectations (game pace, defensive schemes, run/pass balance)
- Key statistical arguments and edge justifications
- Explicit conditions, uncertainties, or risk factors cited

### Step 2: Compare Each Claim with Reality
Classify every meaningful prediction against official post-game box scores:
- **Correct**: Outcome matched prediction and expected dynamics.
- **Partially Correct**: Direction was right, but margin/volume diverged significantly.
- **Incorrect**: Outcome failed to materialize.
- **Cannot be Verified**: Incomplete data or metric not captured in official box score.

### Step 3: Separate Outcome Accuracy from Reasoning Quality
Evaluate results along two orthogonal axes:
- **Outcome Accuracy**: Did the event happen?
- **Reasoning Quality**: Were the logical and statistical arguments sound prior to kickoff/first pitch?
Categorize into:
1. *Right for the right reasons* (high skill, sound process)
2. *Right for the wrong reasons* (lucky variance masking bad logic)
3. *Wrong despite good reasoning* (unavoidable tail-risk variance)
4. *Wrong because of flawed reasoning* (analytical failure)

### Step 4: Identify Decisive Differences
Determine the true game catalysts and contrast with pre-game expectations:
- Unexpected player performance or usage spikes/collapses
- In-game injuries, early benchings, or minute/pitch restrictions
- Tactical adjustments and second-half game script shifts
- Extreme turnover, red zone, or shooting/finishing variance
- High-leverage sequencing (stranding runners, late penalties)

Distinguish between factors the model *should* have anticipated vs. genuine random variance.

#### Mandatory In-Game Injury Exit Attribution & Anti-Overreaction Rule (`R-INJ-01`)
Whenever a primary starter (`>= 75%` snap baseline) misses an `OVER` prop with anomalously low opportunity volume (`<= 2` targets or carries) while a direct backup at the same position sees a sudden snap/target spike (e.g., `Terry McLaurin` catching `1` pass for `27` yards [`54.5%` of his `49.5` line] on `1` target before exiting with an in-game injury, while backup boundary WR `Treylon Burks` logs `4` rec / `5` tgt for `66` yards in his vacated snaps = `93` combined boundary WR yards):
1. **Verify In-Game Injury Exit First:** Never attribute a `1-target` starter line to "defensive bracket coverage" or "split target share" without checking for an in-game injury exit and backup replacement production.
2. **Classify as Sound Process / In-Game Injury Variance:** If the player was on pace (`>= 50%` of line cleared on their opening catch/touch) and the vacated role easily cleared the prop threshold, classify the wager under **Category 3: Wrong despite good reasoning (`SOUND PROCESS / IN-GAME INJURY VARIANCE`)**.
3. **Forbid Post-Hoc Rule Penalties:** Never downgrade an Alpha WR1's tier (`Heuristic #9`) or invent a restrictive target-share rule off an in-game injury exit.

### Step 5: Detect Analytical Mistakes
Screen for common prediction pitfalls:
- Overweighting recent small samples (e.g. L5 hit-rate chasing)
- Ignoring opponent defensive efficiency or matchup splits
- Narrative-driven confirmation bias
- Failure to account for active roster shifts or inactive lists
- Misinterpreting conditional vs. absolute win probabilities
- Chasing heavily juiced lines without genuine positive EV

### Step 6: Produce the Scorecard (0–10 Scale)
Score the analysis across six dimensions:
1. **Result Prediction Accuracy**
2. **Statistical Reasoning**
3. **Tactical / Game Understanding**
4. **Player / Team Assessment**
5. **Risk & Uncertainty Handling**
6. **Overall Analysis Quality**

Provide a concise, evidence-grounded rationale for each score.

### Step 7: Distill Key Actionable Lessons
Identify 3–5 concrete lessons to upgrade future analyses:
- What went right or wrong
- Why it mattered structurally
- How future pipeline runs or prompts must adapt (e.g. volume haircuts, side restrictions, liquidity thresholds)

### Step 8: Rewrite Counterfactual Pre-Game Conclusion
Re-author an optimal pre-game conclusion using **only** information available before game start. Never leak hindsight or in-game outcomes into the rewrite.

---

## Output Template

Deliver the final audit structured as follows:

```markdown
### Verdict
[2–4 sentence executive summary]

### Prediction Check
| Original Claim | Pre-Game Stance & Odds | Actual Game Result | Verdict | Explanation |
| :--- | :--- | :--- | :--- | :--- |
| ... | ... | ... | ... | ... |

### What the Analysis Got Right

### What the Analysis Got Wrong

### What Actually Decided the Game

### Reasoning vs. Outcome
- Right for the right reasons: ...
- Right for the wrong reasons: ...
- Wrong despite good reasoning: ...
- Wrong because of flawed reasoning: ...

### Scorecard
- Result Prediction Accuracy: X/10
- Statistical Reasoning: X/10
- Tactical/Game Understanding: X/10
- Player/Team Assessment: X/10
- Risk & Uncertainty Handling: X/10
- Overall Analysis Score: X/10

### Key Lessons

### Improved Pre-Game Analysis (Zero Hindsight)

### Confidence
- Level: Low / Medium / High
- Supporting Data & Gaps: ...
```

## Week 6 Calibration Audit Rules (R-INJ-01 & Modeling Refinements)
1. **In-Game Injury Exit Attribution (R-INJ-01):**
   - When auditing player props where the athlete suffered an early in-game exit (e.g. Terry McLaurin in MNF-3 leaving after Q1 on pace to clear), explicitly grade and classify the outcome as `LOSS (INJURY EXIT)` rather than attributing the miss to model sizing, scheme misread, or flawed pregame projections.
2. **2nd-Half Clock-Bleed Verification (R-TOT-01):**
   - When auditing game totals in blowouts (|1H margin| >= 10.0), evaluate whether full-game pace suffered 2nd-half clock bleed (-1.0 drive per team).
3. **Underdog QB Volume Guard (R-PROP-01):**
   - Check that underdog QBs (+6.0 or higher) in pass-heavy negative scripts or shootouts (>= 51.0) were never recommended for PASS_COMP or PASS_ATT UNDERs.
4. **Underdog RB Carry Share Threshold (R-PROP-02):**
   - Verify that road underdog RBs (+4.5 or higher) recommended for RUSH_ATT OVER possessed >= 65% carry share.
5. **Alpha Target Share Audit (R-PROP-05):**
   - Confirm that pass-catchers treated as script-proof solo alphas command >= 28% target share.
6. **Alternate Floor Validation (R-ALT-01):**
   - Ensure all recommended alternate floor ladders satisfied L5 >= 80% and L10 >= 70% hit rates.
7. **Weather Under Correlation Audit (REMOVE #1):**
   - Check that foul weather games did not stack correlated full-game and team-total unders on top of 1H unders.
```
