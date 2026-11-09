# Reconciliation: the public GitHub "accepted" success criteria (2026-10-05) against the current documents

Why this exists. On 2026-11-08 the public GitHub repository's two documents-only commits (`f320f7a`, `e736dbb`, 2026-10-05) were
merged into this repository and archived verbatim in `docs/archive/RESEARCH_SUCCESS_CRITERIA_github_2026-10-05.md` and
`docs/archive/RESEARCH_PROTOCOL_github_2026-10-05.md`. The success-criteria text is headed "ACCEPTED, 2026-10-05" and only 1% of its
lines appear in the current documents, so it is a different document, not a stale copy. This table classifies each of its sections
against the current position (ADR-017 on 2026-10-13, ADR-020 on 2026-10-25, ADR-021, the Todoist owner approvals) and the code.

**This is a reading, not a decision.** Nothing here changes a rule; every row marked CONFLICT or NOT IN CURRENT DOCS needs the owner.
Code claims are from a search of `src`, `scripts`, `api`, `sql` and the live predictions table on 2026-11-08 and say "not found", not
"does not exist". Nothing was checked on the live website.

| # | Section of the 2026-10-05 text | Current position | Status |
|---|---|---|---|
| 1 | **Research success** (reproducible, immutable, calibrated, beats baselines, no metric hides a failure) | `RESEARCH_CHARTER.md`, ADR-017 ("Calibration, Brier/log loss, benchmark performance and sample size remain mandatory context") | SAME in substance |
| 2 | **Accuracy objectives**: >=80% raw accuracy per league and per prop | ADR-020 (2026-10-25): the 80% goal became a calibration goal, tolerance +/-5 then +/-3 points. ADR-017 is marked partly superseded | SUPERSEDED by ADR-020 |
| 2b | ...and "a league or prop cannot earn success from accuracy alone: it must also show **positive skill versus its predefined benchmark**" | The idea survives as "benchmark performance remains mandatory context" (ADR-017/020); no rule requiring positive skill for a designation was found | PARTLY CARRIED; the hard requirement is not in the current docs |
| 2c | **Public accuracy claims must show the denominator and scope** (accuracy, N, league, market, model version, cohort); standalone "84% accurate" prohibited | No such rule found in the current docs or code (`CLAIMS.md` maps claims to tests but does not state it) | NOT IN CURRENT DOCS. Whether the live site complies was not checked |
| 3 | **Evidence gates** 350 / 750 / 1,250 | ADR-017, ADR-020, `src/evaluation/evidence.py` | SAME |
| 3b | ...cohort **capped at three completed seasons**; N 750-1,249 may be "Strong Evidence", only N>=1,250 "Mature" | The cap and the "Strong Evidence" label were not found. ADR-020 uses "Insufficient Evidence" below the gates | NOT IN CURRENT DOCS |
| 3c | Historical walk-forward never counts toward the live gate | ADR-017 | SAME |
| 4 | **Early trajectory**: Bayesian posterior probability of reaching 80%; On Track >=50%, At Risk 5-50%, Projected Failure <5%; recovery to On Track needs >=60% (anti-flapping) | ADR-017 keeps the vocabulary but no thresholds; ADR-020 says the On Track / At Risk labels "have no operational definition yet"; the estimator was restated against the calibration tolerance (owner approval 2026-10-29: simulation-based, 10-point bands, below-5% warning disabled until review) | CONFLICT / SUPERSEDED in method; the **numeric thresholds (50%, 5%, 60%) have no home** in the current documents. Owner: do they carry over? |
| 5 | **Fixed soccer prediction surface**: every fixture produces a predefined list (1X2, BTTS, game goals 2+..5+, team goals 1+..4+ per team, clean sheets, match corners 4+..12+, team corners 4+..12+, saves 3+..7+, top-5 goalscorers and top-5 assists per team); "the model may not abstain from difficult markets" | Not what production does. `src/predictions/generator.py` selects up to `SLATE_SIZE = 20` predictions per fixture inside `TARGET_BAND = (0.60, 0.75)`. Markets observed in predictions created since 2026-10-01: CORNERS (lines 3.5-6.5), PLAYER_GOALS, SOT, PLAYER_SAVES (3.5 only), 1X2, CARDS, BTTS, TOTAL_GOALS (2.5 only). No clean-sheet, team-goal, match-corner or assist market was found (assists are stored per player but not predicted) | **CONFLICT.** The accepted text prescribes an abstention-free surface; production selects. This is the largest gap |
| 5b | **Player-event grading**: Top-5 hit rate (raw and appearance-adjusted) plus per-player Brier/log loss; lineup context annotated; morning and lineup-confirmed forecasts graded separately | No top-5 hit-rate grading or appearance-adjusted metric found. Morning vs lineup-confirmed PLAYER_GOALS/SAVES forecasts exist as separate model versions (ADR-010) | NOT IMPLEMENTED (partly) |
| 6 | **Voids and rescheduled fixtures**: graded VOID, excluded from denominators, counts public; a rescheduled fixture gets a fresh forecast | `prediction_grades.outcome = 'void'` with `void_reason`, `v_graded_predictions` excludes voids, ADR-012 voids stale slates and regenerates | SAME in practice. "Void counts remain public" not checked |
| 7 | **Benchmarks and concept drift**: frozen naive benchmark from the previous three completed seasons, documented fallback, separate rolling benchmark | Not found in docs or code ("frozen benchmark", "concept drift" have no hits) | NOT IN CURRENT DOCS / NOT IMPLEMENTED |
| 8 | **Model lineage and evidence resets**: routine retraining does not reset N; a material methodology change resets the lineage to N=0; previous histories kept; gate-by-gate comparison | ADR-017: "a model change creates a new versioned track record; history is never rewritten". The explicit "routine retraining does not reset N" rule and the N=0 reset examples are not stated | PARTLY CARRIED |
| 9 | **Champion/challenger**: a challenger is eligible for promotion at **N>=350** if it meaningfully improves, shows no calibration regression, and uncertainty analysis supports it; retire at N=350 / 750 per the stated rules | ADR-021 and Todoist `6hqqP99w59C6F7vf` (owner approval 2026-10-25, reaffirmed 2026-11-04): each challenger needs **>=1,250 live graded predictions**, independent validation and explicit approval; no automatic promotion | **CONFLICT.** 350 vs 1,250. The later approval governs unless the owner says otherwise |
| 10 | Champions may differ by league; league x prop specialization must earn its complexity at N>=350 | ADR-021: one champion per league/market cohort | SAME in substance (gate number differs, see 9) |
| 11 | **Symmetric public evidence** for every promotion and retirement; failed challengers stay public | Public champion-vs-challenger table is not built (ADR-021 "still open") | NOT IMPLEMENTED |
| 12 | **Preregistration** before the first graded prediction of a confirmatory experiment; exploratory findings labelled and confirmed on an untouched cohort | `docs/EXPERIMENT_REGISTRY.md` and the registry-first practice | SAME |
| 13 | **Project-level interpretation**: forecasting research platform, not a betting-tip product; benchmark hierarchy naive, incumbent, market | `RESEARCH_CHARTER.md` ("not a betting-tip product"); the three-level benchmark hierarchy is not stated as such | PARTLY CARRIED |

## What I would put to the owner (short list)

1. **Fixed prediction surface (row 5).** Is the abstention-free surface still in force? If yes, the production slate (selection by band, 20 per fixture) does not meet it and several named markets do not exist. If no, record that it was superseded.
2. **Challenger gate (row 9).** Confirm 1,250 (ADR-021) over 350.
3. **Status thresholds (row 4).** Keep 50% / 5% / 60% as the On Track, At Risk, Projected Failure and recovery levels under the calibration-based estimator, or define new ones.
4. **Frozen benchmark and positive-skill requirement (rows 2b, 7).** In force or not; neither exists in code.
5. **Public claim format (row 2c).** In force or not; if in force, a check of the live site is outstanding.
6. **Three-season cohort cap and the "Strong Evidence" label (row 3b).**

None of this changes the evidence gates, the immutability rules or ADR-020's calibration goal.
