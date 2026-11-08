"""
Does a trailing league offset fix the xG-free MLS props model (CORNERS, SOT)?

Pre-registered in docs/EXPERIMENT_REGISTRY.md ("Pre-registration, a trailing
league offset on the xG-free MLS props model", 2026-11-08), committed before this
script was run on any outcome. Read-only: one SELECT, no writes.

  A  live configuration: market's league set without MLS, all features; MLS scored with xG missing
  B  pooled model without the two xG features (league set plus MLS)
  D  B plus a TRAILING league offset (window 1000 rows, min 200, else training-pool mean)
  E  D with an MLS-only training set

The offset is causal: it uses only rows of the league with a strictly earlier kickoff, including
earlier matches of the holdout season, which is what a live slate knows.

    python scripts/experiment_props_mls_trailing_offset.py --market SOT
    python scripts/experiment_props_mls_trailing_offset.py --market CORNERS
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "packages", "dixon-coles", "src"))

import numpy as np
import pandas as pd
import psycopg2
from scipy.stats import poisson

from calibration_check import assess
from experiment_props_mls_no_xg import MLS, load_all
from experiment_props_new_league import boot_ci, fit, ll_rows, predict_mu
from experiment_props_time_offset import fit_time_offset, predict_time_offset, trailing_offsets
from generate_slate import PROPS_MARKETS, lgb

WINDOW = 1000   # registered; the Bundesliga study used 600 because a Bundesliga season is ~612 rows
MIN_ROWS = 200


def run_holdout(df: pd.DataFrame, market: str, holdout: str) -> dict:
    spec = PROPS_MARKETS[market]
    full = spec["features"]
    noxg = [f for f in full if not f.startswith("xg_")]
    lines = spec["lines"]
    live_leagues = set(spec["leagues"]) - {MLS}

    mls = df[df.league == MLS]
    test_raw = mls[mls.season == holdout].dropna(subset=noxg)
    cutoff = test_raw.kickoff.min()
    before = df.kickoff < cutoff
    pool_mask = before & df.league.isin(live_leagues | {MLS})
    pool_filtered = df.dropna(subset=noxg)  # rows that pass the xG-free training filter, whole timeline
    fb = float(pool_filtered.loc[pool_filtered.index.isin(df.index[pool_mask]), "y"].mean())
    off = trailing_offsets(pool_filtered, fallback=fb, window=WINDOW, min_rows=MIN_ROWS)
    d = pool_filtered.assign(off=off)

    train_d = d[d.index.isin(df.index[pool_mask])]
    train_e = train_d[train_d.league == MLS]
    test = d[(d.league == MLS) & (d.season == holdout)]
    train_a = df[before & df.league.isin(live_leagues)].dropna(subset=full)
    train_b = df[pool_mask].dropna(subset=noxg)

    y, ids = test["y"].to_numpy(), test["match_id"].to_numpy()
    out: dict = {"holdout": holdout, "n_test": len(test), "mean_actual": float(y.mean()),
                 "offset_mean": float(test["off"].mean()), "mu": {}, "ll": {}, "calib": {}}
    for tag, train, feats in (("A", train_a, full), ("B", train_b, noxg)):
        model, cals = fit(train, feats, lines)
        mu = predict_mu(model, test, feats)
        out["mu"][tag], out["ll"][tag] = float(mu.mean()), ll_rows(y, mu)
        probs = {ln: cals[ln].predict(1 - poisson.cdf(np.floor(ln), mu)) for ln in lines}
        out["calib"][tag] = {ln: assess(probs[ln], (y > ln).astype(int), ids, n_boot=1000, seed=0) for ln in lines}
    for tag, train in (("D", train_d), ("E", train_e)):
        model, cals = fit_time_offset(train, noxg, lines)
        mu = predict_time_offset(model, test, noxg)
        out["mu"][tag], out["ll"][tag] = float(mu.mean()), ll_rows(y, mu)
        probs = {ln: cals[ln].predict(1 - poisson.cdf(np.floor(ln), mu)) for ln in lines}
        out["calib"][tag] = {ln: assess(probs[ln], (y > ln).astype(int), ids, n_boot=1000, seed=0) for ln in lines}
    out["n_train"] = {"A": len(train_a), "B": len(train_b), "D": len(train_d), "E": len(train_e)}
    out["gain_d_vs_a"] = boot_ci(out["ll"]["A"] - out["ll"]["D"], ids)
    out["gain_d_vs_b"] = boot_ci(out["ll"]["B"] - out["ll"]["D"], ids)
    out["gain_d_vs_e"] = boot_ci(out["ll"]["E"] - out["ll"]["D"], ids)
    return out


def verdict(p: dict, s: dict) -> dict:
    r1 = p["gain_d_vs_a"][1] > 0 and s["gain_d_vs_a"][0] > 0
    r2 = not any(r["fail"] for r in p["calib"]["D"].values())
    r4 = abs(p["mu"]["D"] / p["mean_actual"] - 1) <= 0.03
    return {"R1": r1, "R2'": r2, "R4": r4, "recommend": all((r1, r2, r4))}


def report(market: str, p: dict, s: dict) -> None:
    ok = lambda v: "PASS" if v else "FAIL"  # noqa: E731
    print(f"\n===== MLS {market}: A live | B xG-free pooled | D B+trailing offset | E D, MLS-only =====")
    for r in (p, s):
        print(f"\nHoldout MLS {r['holdout']}: {r['n_test']} team-matches; train rows {r['n_train']}")
        print(f"  mean actual {r['mean_actual']:.3f} | mean trailing offset {r['offset_mean']:.3f}")
        print("  predicted: " + " | ".join(f"{t} {r['mu'][t]:.3f} ({r['mu'][t] / r['mean_actual'] - 1:+.1%})"
                                           for t in "ABDE"))
        print("  Poisson log loss: " + "  ".join(f"{t} {r['ll'][t].mean():.4f}" for t in "ABDE"))
        for label, key in (("A minus D (positive = D better)", "gain_d_vs_a"), ("B minus D", "gain_d_vs_b"),
                           ("E minus D (positive = D better)", "gain_d_vs_e")):
            g = r[key]
            print(f"  {label:34s} {g[0]:+.4f}  95% [{g[1]:+.4f}, {g[2]:+.4f}]")
    for r in (p, s):
        print(f"\nR2' on MLS {r['holdout']} (99% intervals):")
        for tag in "ABDE":
            res = r["calib"][tag]
            print(f"  model {tag}: {'FAIL' if any(x['fail'] for x in res.values()) else 'pass'}")
            for line, x in res.items():
                print(f"    Over {line}: shift {x['shift']:+.3f} [{x['shift_ci'][0]:+.3f}, {x['shift_ci'][1]:+.3f}]"
                      f"{' FAIL' if x['shift_fail'] else ''}   slope {x['slope']:.3f} "
                      f"[{x['slope_ci'][0]:.3f}, {x['slope_ci'][1]:.3f}]{' FAIL' if x['slope_fail'] else ''}")
    v = verdict(p, s)
    print(f"\nVerdict (candidate D): R1 skill {ok(v['R1'])} | R2' calibration {ok(v['R2' + chr(39)])} "
          f"| R4 bias {ok(v['R4'])} -> {'RECOMMEND D FOR MLS' if v['recommend'] else 'DO NOT RECOMMEND'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", required=True, choices=["CORNERS", "SOT"])
    args = ap.parse_args()
    if lgb is None:
        raise SystemExit("lightgbm not installed")
    conn = psycopg2.connect(os.environ.get("FUTBOL_DSN", "host=futbol-db dbname=futbol user=futbol"))
    conn.set_session(readonly=True)
    df = load_all(conn.cursor(), args.market)
    conn.close()
    print(f"{len(df)} rows: " + ", ".join(f"{k} {v}" for k, v in df.league.value_counts().items()))
    report(args.market, run_holdout(df, args.market, "2026"), run_holdout(df, args.market, "2025"))


if __name__ == "__main__":
    main()
