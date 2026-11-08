# My calibration fix never shipped

I want to describe a specific kind of bug that I think doesn't get
talked about enough, because it doesn't look like a bug at all while
it's happening. No stack trace. No failing test. No incident. Just a
fix that was real, correct, reviewed, and completely absent from
production for weeks — while everyone involved, including me,
believed it was live.

## The actual problem it was supposed to fix

This project's props models — corners, shots on target, that kind of
market — are LightGBM models predicting a Poisson-distributed count,
then converting that into "probability the count is over/under some
line." Raw model output for that kind of prediction is a well-known
liar. A model that's never been checked against reality will hand you
a number like "73% likely" that, over enough repeated bets, comes true
something closer to 55% of the time. Confident, and wrong in a
specific, correctable direction.

The correction for this is isotonic regression: instead of trusting
the model's raw output, you fit a second, much simpler model whose
only job is "given this model said 73%, how often was it actually
right, historically?" — and you report *that* number instead. Done
right, this is what actually makes a stated probability honest rather
than just confident-sounding.

I built this. It lived in `src/models/props.py`. It worked in testing.
It was calibrated correctly, validated against held-out data, and by
every reasonable definition of "done," it was done.

## What "done" actually meant

Here's the real commit message from the fix that eventually corrected
this, months later:

> The slate generator refit a LightGBM model from scratch for every
> fixture and every market. That made predictions unreproducible,
> wrote one meaningless `model_versions` row per fixture
> (`version_tag` was `"{home}_v_{away}_{date}"`, `training_window` was
> the literal string `"live_fit"`), and left nowhere for a calibrator
> to live — so the raw Poisson tail probability was what reached the
> ledger. **The isotonic calibration in `src/models/props.py` was
> never imported by anything.**

That last sentence is the whole story. The calibration module existed.
It was correct. It was never called by the code the real nightly
pipeline actually runs. The live slate generator had its own separate
path that refit a model from scratch for every single fixture, threw
the raw output straight into the prediction ledger, and never once
touched the calibrator that was supposed to sit between "model says"
and "site publishes."

Every prediction the site made during that window was real — locked
before kickoff, graded honestly, published either way, exactly per
the ledger's own rules. It just wasn't calibrated the way I believed
it was.

## Why nothing caught it

This is the part that actually matters, more than the bug itself.
Nothing about the running system looked broken. The site loaded. The
predictions looked plausible — a Poisson tail probability isn't
*obviously* wrong just by eyeballing it, especially for someone who
already believes the calibration layer is in the loop. The commit
history read like a finished feature. If you'd asked me, at the time,
"is the calibration wired in," I would have said yes, correctly
remembering that I built it, tested it, and merged it.

What I hadn't done was open the actual file the CronJob executes and
check, line by line, what it imports. The gap wasn't in the code I
wrote — the calibrator was genuinely correct. The gap was between "I
built this and it works" and "this is in the path that runs in
production, tonight, unattended." Those are two different claims, and
only one of them was ever actually verified.

## What it looks like now that it's real

Isotonic calibration is fit on out-of-fold predictions only — never on
the same data the underlying model trained on, since checking a
model's confidence against data it already memorized just tells you
it's confident, not that it's right.

### Historical figure, as originally published (dated)

When I first wrote this I quoted a live number: MLS corners predictions
stating an average confidence of 44.5% and realizing a 47.5% hit rate.
That sentence was wrong in two ways, and I'm leaving the number in
place with its real provenance instead of deleting it.

- **Cohort.** Re-derived from the ledger on 2026-11-08, 44.5% stated is
  the MLS corners **over** picks only, created 2026-07-12 to 2026-08-03
  (478 graded picks, 44.5% stated, 48.1% realized; the stated figure
  matches, but I can't reproduce the 47.5% I quoted, which is 0.6
  points lower, and I don't know which exact cut it used). It never included the
  unders, which state much higher confidence.
- **Era.** Those picks were made before the calibration fix
  (committed 2026-08-01) had been running, so they are mostly the raw
  Poisson era, not evidence that the corrected pipeline was calibrated.
  "Once it was wired in" was not what that number measured.

### Update, 2026-11-08: what the ledger says since the fix

From 2026-08-22 to 2026-11-05, MLS corners, graded picks only. Gaps
are realized minus stated, with 95% intervals that resample whole
matches because several lines come from the same match.

| MLS corners, since 2026-08-22 | Picks | Stated | Realized | Gap (95% CI) |
|---|---|---|---|---|
| Overs | 354 | 65.4% | 70.6% | +5.2 pts (-0.3 to +10.9) |
| Unders | 697 | 67.3% | 61.3% | -6.0 pts (-10.4 to -1.7) |
| Pooled | 1,051 | 66.6% | 64.4% | -2.2 pts (-5.1 to +0.6) |

The pooled row looks fine, and that is the problem with pooling: the
overs run under-confident and the unders over-confident, and they
partly cancel. Only the unders' interval excludes zero. For the
0.70-and-up picks, MLS unders are 74.5% stated against 68.0% realized
(269 picks, -6.4 points, interval -11.8 to -1.0). Across all five
leagues in the ledger the unders gap is -3.3 points (interval -6.6 to
-0.0, 1,230 picks) and the overs gap is +1.4 (interval -2.8 to +5.5,
675 picks); no other league's unders or overs interval excludes zero
on its own, but each has only 38 to 174 picks.

What changed in my conclusion. I wrote that "a handful of points of
gap on hundreds of predictions is what an honestly-calibrated model
actually looks like." A gap of a few points on a few hundred picks is
indeed within sampling noise for most single cells here. But MLS
unders are a cell where the gap is distinguishable from noise, and
there is a known cause: the corners model is not trained on MLS rows
(MLS has no xG features) and scores MLS with those features missing.
The fix I described works for the leagues the model trains on; it does
not make MLS calibrated. I treat that as an open modelling problem,
not as evidence that the calibration layer is broken.

Caveats: the ledger holds the picks the slate selected, not every
candidate, so selection could contribute; about thirty cuts of this
kind were looked at across the investigation, so one or two intervals
excluding zero is roughly what chance alone produces; and the window
is nine weeks of one season. Method and the fuller investigation are in
`docs/EXPERIMENT_REGISTRY.md` (2026-10-27 entry).

## The actual lesson

I don't think the lesson here is "write more tests," though tests
help. The lesson is narrower and less comfortable: a fix isn't shipped
because you wrote it, tested it, and merged it. It's shipped when
it's in the exact file, in the exact function, that the thing running
in production actually calls tonight. Those can quietly diverge — a
new pipeline entry point gets built, an old one keeps running, a
"temporary" code path outlives the thing that was supposed to replace
it — and nothing about the system will tell you that happened. It just
sits there, correct and unused, until someone goes and actually reads
the code that runs instead of trusting that it does what the last
commit message said.
