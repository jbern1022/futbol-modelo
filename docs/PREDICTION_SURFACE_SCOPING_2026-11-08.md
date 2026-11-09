# Scoping: building the "fixed soccer prediction surface" (2026-10-05 text)

Follows `docs/RESEARCH_CRITERIA_RECONCILIATION_2026-11-08.md`, row 5. **This is scoping only: nothing is built, and it does not
say the surface should be built.** Whether the 2026-10-05 requirement is still in force is the owner's question. Facts below were
measured on 2026-11-08 (read-only SQL and code reading); effort figures are my estimates and are marked as such.

## 1. What the surface asks for, and what exists today

| Required market (2026-10-05) | Today | What it would take |
|---|---|---|
| 1X2 | emitted | nothing |
| Both teams to score | emitted (one side) | nothing |
| Game goals 2+, 3+, 4+, 5+ (over 1.5 / 2.5 / 3.5 / 4.5) | only over 2.5 emitted | **derivable now**: `derive_markets` already returns `over_1.5` to `over_4.5`. Add candidates; grader and market already exist |
| Team goals 1+, 2+, 3+, 4+ per team | not produced | **derivable now** from the same score matrix (marginals), one small function. New market name, grader branch |
| Clean sheet per team | not produced | **derivable now**: `derive_markets` returns `home_clean_sheet` and `away_clean_sheet`. New market name, grader branch |
| Team corners 4+, 6+, 8+, 10+, 12+ (lines 3.5 .. 11.5) | CORNERS lines 3.5, 4.5, 5.5, 6.5, only inside the emission band | extend the line list and train isotonic calibrators for 7.5 / 9.5 / 11.5; tails are sparse |
| Match-total corners 4+, 6+, 8+, 10+, 12+ | not produced | **needs its own model** (section 3) |
| Saves 3+ .. 7+ (lines 2.5 .. 6.5) | PLAYER_SAVES line 3.5 only | add lines to the existing model; depends on the zero-save NULL issue (section 3) |
| Top-5 goalscorers per team | `top_goal_threats(n=2)` per team, kept only if in the probability band | top-N selection mode (n=5, no band), plus the Top-5 hit-rate metric |
| Top-5 assist providers per team | **nothing**: assists are stored per player but no market, model or grader | full new market (section 3) |

Database facts that apply to every new market name: the `predictions_market_check` constraint lists the allowed markets
(CLEAN_SHEET, TEAM_GOALS, MATCH_CORNERS and PLAYER_ASSISTS are not in it), the grader (`src/grading/grader.py`) has branches only for
1X2, BTTS, TOTAL_GOALS/POINTS, MONEYLINE, SPREAD and a generic "count market with an observed value", the web labels live in
`web/lib/markets.ts`, and the API schemas list markets. So each new market is a **migration + grader branch + label + API/web change**,
all of which need a deploy.

## 2. Three groups by effort (estimates, engineer-days including tests; not measured)

| Group | Markets | Estimate | Why |
|---|---|---|---|
| **A. Derivable from the Dixon-Coles score matrix, no new model** | game goals lines, team goals, clean sheets | 3 to 5 days total | probabilities already computed or one marginal sum away; one migration for the new market names; grader branches are score-based |
| **B. Existing props models, new lines or selection** | team corners tails, saves lines, top-5 goalscorers | 5 to 8 days | calibrators per new line, a no-band emission mode, the Top-5 metric |
| **C. New models** | match-total corners; assists | 5 to 8 days (corners), 8 to 12 days (assists) | see section 3 |
| **D. Policy and plumbing** | remove abstention (emit every line), grouping in the API/web, evidence rules for correlated predictions | 5 to 8 days | section 4 |

A first useful slice is group A on its own: about 13 new predictions per fixture (3 extra game-goal lines, 8 team-goal, 2 clean-sheet),
one migration, no new model, and it exercises the whole new-market path (constraint, grader, label, API) before the harder ones.

## 3. Findings that change the plan (measured)

1. **An 80% Top-5 hit rate is not reachable.** The Top-5 hit rate asks whether any of a team's five most likely scorers scored. A
   team scored at all in only **72 to 78%** of team-matches (Bundesliga 77.5%, EPL 75.1%, La Liga 72.3%, Serie A 72.1%; 2021-22 to
   2025-26, league scores, own goals not removed), so even a perfect ranking cannot reach 80%. For assists the ceiling is lower still:
   a team had at least one recorded assist in **54 to 67%** of team-matches. The metric can still be reported; the 80% stretch
   target attached to it cannot be met on this data.
2. **Match-total corners cannot be built from the two team models.** Home and away corners are *negatively* correlated
   (-0.21 to -0.34 depending on league), so the variance of the match total (about 11) is well below the sum of the team variances
   (about 15 to 17). Treating the two teams as independent and adding them would give totals that are too spread out. It needs a
   direct match-level model plus its own calibrators.
3. **Assists are a new data dependency.** The field is present on every player row in the four leagues, but the three EPL seasons
   loaded from FBref (2021-22, 2022-23, 2025-26) carry FBref-origin player rows whose rights are unresolved
   (`docs/DATA_SOURCE_DEPENDENCIES_2026-11-08.md`); training an assists model would extend that dependency. The recording rate is also
   provider-dependent (0.81 to 1.14 assists per team-match across seasons).
4. **Saves depend on the zero-save NULL convention.** API-Football returns null saves for zero-save games, and those rows are
   excluded from the training label by design. Thresholds of 3+ and above are less exposed than low lines, but the effect on the
   saves calibration has not been measured.
5. **Volume.** Today about 24 predictions per fixture (EPL 24.3, La Liga 24.4, Serie A 24.7, MLS 23.2; Bundesliga 11.0 so far, it only
   launched on 2026-10-28). The full surface is about **63 per fixture** (1X2 3, BTTS 1, game goals 4, team goals 8, clean sheets 2,
   match corners 5, team corners 10, saves 10, goalscorers 10, assists 10), roughly 2.6 times today. At about 9 to 10 fixtures a week in
   each big league and 14 in MLS (50.6 a week in total), that is about **3,200 predictions a week**, against about 1,200 now.

## 4. Policy consequences (for the owner, not engineering choices)

- **No abstention changes the evidence picture.** Today a prediction is emitted only inside a probability band
  (`TARGET_BAND = (0.60, 0.75)`; props over 0.55-0.80, under 0.20-0.45). Emitting every line fills the tails, which adds
  calibration evidence in bands that have almost none today. Measured base rates (four leagues, 2021-22 to 2025-26): 2+ game goals in
  77.2% of matches, 5+ in 15.5%; one team scoring 3+ in 17.1% and 4+ in 6.3%; a clean sheet in 25.9% of team-matches. Bands near the
  ends have different precision than the middle ones (the interval half-width shrinks as the rate moves away from 50% at a given
  n), so ADR-020's +/-5 and +/-3 point tolerances would need to be read band by band; ADR-020 already requires the interval to be
  reported next to each band.
- **Predictions from one match are strongly dependent.** With about 63 per fixture instead of about 24, the gates counted in
  *predictions* (350 / 750 / 1,250) would be reached sooner on paper while the independent information per match grows much more
  slowly. The approved projected-failure method already keeps predictions from the same match together; the gates themselves would
  need a stated rule (count matches, or count predictions with a design effect).
- **Every new market is a new evidence cohort starting at zero** (ADR-017 consequence; cohort = league + market + model version,
  ADR-020). Time to a band's gate is `gate / (fixtures per week x predictions per fixture in that band)`: a band that receives one
  prediction per fixture takes about 37 weeks to reach 350 and about 133 weeks (roughly three seasons) to reach 1,250 in a league with
  9.4 fixtures a week. Bands that receive several predictions per fixture fill faster; sparse tail bands slower.
- **Each market that goes live is public output** (track record, fixture pages) and needs the provider-rights position for its data.
- **The abstention-free surface changes what "hit rate" means** on the site (the 60-75% band headline would become one slice of many).

## 5. Suggested order if the owner confirms the surface (a proposal)

1. **Group A** as one change: migration for CLEAN_SHEET and TEAM_GOALS, derive and emit the extra game-goal lines, grader branches,
   labels, tests. First proof of the new-market path.
2. **Team-corner and saves line extensions** with calibrators trained and checked per line (registry-first, as for the other props).
3. **Top-5 goalscorers** with the no-band mode and the Top-5 metric (reported with its ceiling, not an 80% target).
4. **Match-total corners** model (registry-first, with the negative-correlation finding as its design constraint).
5. **Assists** last, after the data-rights question for the FBref-origin seasons is settled.
6. The evidence rule for correlated predictions and the removal of abstention, decided *before* step 1 goes live, so the new cohorts
   start under a stated rule instead of acquiring one afterwards.

## 6. Not checked

Whether the Dixon-Coles probabilities for the extra goal lines are calibrated (the repo's own notes treat 1X2 / TOTAL_GOALS
calibration as an open question); web and API changes beyond the files named; storage and page-performance effects of about 2.6 times
the rows; the provider rights for each additional market; any bookmaker coverage for the new markets.
