"""
The pre-registered prospective test of the fixed 50/50 goals + xG blend on 2026-27.

Protocol: docs/EXPERIMENT_REGISTRY.md, "Protocol clarification, the prospective 2026-27 test of the fixed
50/50 goals + xG blend" (2026-11-08), committed before any 2026-27 result was scored. Todoist 6hgfJ4qqj8CMxXJ7.
Read-only: one SELECT per league, no writes.

  * w is pinned at 0.5. Other weights are never used to choose anything.
  * GATE: each gated league (EPL, SERIE_A) needs >= 150 final matches with xG on both teams. Below it the
    runner prints the counts and exits 2 WITHOUT scoring, so the test cannot be stopped early on a
    favourable interim number. It is run once, when both leagues first clear the gate.
  * PRIMARY: EPL + SERIE_A pooled per-match RPS difference (blend minus goals-only), bootstrap 95% CI by
    experiment_dc_ridge.ci. PASS = the CI is entirely below 0; anything else is recorded as a fail.
  * Reported, not gating: per league, log loss, optional --also leagues, mean xG per team-match by season
    (a scale check on the API-Football x1.108 rescale), and the smallest mean gain the sample could detect.

Any holdout other than 2026-27 is a REHEARSAL of the machinery on a past season: it prints its result but
is not the registered test and says so.

    python scripts/run_prospective_blend.py
    python scripts/run_prospective_blend.py --holdout 2025-26 --tune 2024-25     # rehearsal
"""
from __future__ import annotations

import argparse
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "packages", "dixon-coles", "src"))

import numpy as np
import pandas as pd
import psycopg2

from experiment_dc_ridge import ci
from experiment_dynamic_ratings import DSN
from experiment_xg_blend import Q, scores, season_preds

REGISTERED_HOLDOUT = "2026-27"
W = 0.5
MIN_MATCHES = 150
GATED = ("EPL", "SERIE_A")
PER_MATCH_SD = 0.035   # RPS-difference SD from the 2026-10-03 pooled interval (n=2,272); for the power note only


def load(conn, league: str) -> pd.DataFrame:
    df = pd.read_sql(Q, conn, params=(league,))
    df["date"] = pd.to_datetime(df["date"])
    return df


def n_with_xg(df: pd.DataFrame, season: str) -> int:
    s = df[df.season == season]
    return int((s.hxg.notna() & s.axg.notna()).sum())


def xg_by_season(df: pd.DataFrame) -> dict[str, tuple[float, float]]:
    """season -> (mean xG, mean goals) per team-match, over matches with xG on both teams. The ratio is a
    steadier scale check than the xG level, which moves with how many goals a season starts with."""
    out = {}
    for season, g in df[df.hxg.notna() & df.axg.notna()].groupby("season"):
        out[season] = (float(pd.concat([g.hxg, g.axg]).mean()), float(pd.concat([g.hg, g.ag]).mean()))
    return out


def score_league(df: pd.DataFrame, holdout: str) -> tuple[np.ndarray, np.ndarray]:
    """(rps_diff, ll_diff) per match, blend (w=0.5) minus goals-only, weekly walk-forward."""
    seasons = list(dict.fromkeys(df.season))
    hold = df[df.season == holdout]
    hist = df[df.season.isin(seasons[:seasons.index(holdout)])]
    preds = season_preds(hist, hold)
    r0, ll0 = scores(preds, hold, 0.0)
    r1, ll1 = scores(preds, hold, W)
    return r1 - r0, ll1 - ll0


def detectable(n: int) -> float:
    return 1.96 * PER_MATCH_SD / math.sqrt(n)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", default=REGISTERED_HOLDOUT)
    ap.add_argument("--tune", default="2025-26", help="unused (w is fixed); kept so the command mirrors the script")
    ap.add_argument("--also", nargs="*", default=[], help="extra leagues, reported only (e.g. LA_LIGA)")
    ap.add_argument("--min-matches", type=int, default=MIN_MATCHES)
    args = ap.parse_args()
    registered = args.holdout == REGISTERED_HOLDOUT

    conn = psycopg2.connect(DSN)
    conn.set_session(readonly=True)
    data = {lg: load(conn, lg) for lg in (*GATED, *args.also)}
    conn.close()

    counts = {lg: n_with_xg(data[lg], args.holdout) for lg in GATED}
    print(f"{'REGISTERED TEST' if registered else 'REHEARSAL (not the registered test)'}: holdout {args.holdout}, "
          f"w={W}; final matches with xG on both teams: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    if registered and any(v < args.min_matches for v in counts.values()):
        print(f"GATE NOT CLEARED: each of {', '.join(GATED)} needs >= {args.min_matches}. Not scored.")
        sys.exit(2)

    diffs, lls = {}, {}
    for lg in GATED:
        diffs[lg], lls[lg] = score_league(data[lg], args.holdout)
    pooled = np.concatenate([diffs[lg] for lg in GATED])
    pooled_ll = np.concatenate([lls[lg] for lg in GATED])
    lo, hi = ci(pooled)
    llo, lhi = ci(pooled_ll)
    n = len(pooled)

    print(f"\nPRIMARY, {' + '.join(GATED)} pooled, n={n}: RPS diff (blend minus goals-only) "
          f"{pooled.mean():+.4f}  95% CI [{lo:+.4f}, {hi:+.4f}]")
    print(f"  log loss diff {pooled_ll.mean():+.4f}  95% CI [{llo:+.4f}, {lhi:+.4f}]")
    print(f"  smallest mean gain this sample can show at 95%: about {detectable(n):.4f} "
          f"(per-match SD {PER_MATCH_SD}, from the earlier pooled interval)")
    for lg in GATED:
        a, b = ci(diffs[lg])
        print(f"  {lg:8s} n={len(diffs[lg])}: RPS diff {diffs[lg].mean():+.4f} [{a:+.4f}, {b:+.4f}]  "
              f"LL diff {lls[lg].mean():+.4f}")
    for lg in args.also:
        d, ll = score_league(data[lg], args.holdout)
        a, b = ci(d)
        print(f"  {lg:8s} n={len(d)} (reported only): RPS diff {d.mean():+.4f} [{a:+.4f}, {b:+.4f}]  "
              f"LL diff {ll.mean():+.4f}")

    print("\nxG scale check by season: mean xG / mean goals per team-match (ratio).")
    print("The 2026-27 xG is API-Football x1.108, earlier seasons Understat; a ratio far outside the earlier")
    print("range would point at the rescale. Not gating.")
    for lg in (*GATED, *args.also):
        print("  " + lg + ": " + ", ".join(f"{k} {x:.2f}/{g:.2f}={x / g:.2f}"
                                         for k, (x, g) in xg_by_season(data[lg]).items()))

    verdict = "PASS" if hi < 0 else "FAIL"
    print(f"\nRegistered rule (RPS CI entirely below 0): {verdict}" + ("" if registered else "  [rehearsal only]"))
    if hi >= 0 and registered and n < 1000:
        print("Note for the result: at this sample a FAIL is expected even if the blend helps "
              "(see the protocol entry); say so, and do not retune w.")


if __name__ == "__main__":
    main()
