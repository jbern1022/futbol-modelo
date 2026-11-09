"""
Do MLS travel distance and time-zone shift move goal rates?

Pre-registered in docs/EXPERIMENT_REGISTRY.md ("Pre-registration, MLS travel distance and time-zone shift as
goal-rate adjustments", 2026-11-08), committed before this script was run on any outcome. Read-only.

One antisymmetric coefficient per feature group, on top of the unadjusted production baseline:
    host rate x exp(b*x),  visitor rate x exp(-b*x)
so the term shifts the home advantage by travel and cannot count it twice.
  G1 distance   x = great-circle km between the two home venues / 1000
  G2 time zone  x = |longitude difference| / 15 hours (solar time, an estimate)
  G3 east       x = hours the visitor moved east (reported only)
Paired design of experiment_rest_congestion.py: RPS / log loss of adjusted vs baseline, bootstrap 95% CIs.

    python scripts/experiment_travel_timezone.py --train 2024 2025 --holdout 2026
    python scripts/experiment_travel_timezone.py --train 2023 2024 --holdout 2025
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
from scipy.optimize import minimize

from experiment_dc_ridge import ci
from experiment_dynamic_ratings import DSN, probs_from_rates
from experiment_rest_congestion import Q, RIDGE, baseline_rates
from features.workload import haversine_km
from train_dixon_coles import rps

LEAGUE = "MLS"
GROUPS = ("G1", "G2", "G3")
VENUES_Q = "SELECT team_id, latitude, longitude FROM futbol.team_venues WHERE latitude IS NOT NULL"


def feature(group: str, host: tuple[float, float], visitor: tuple[float, float]) -> float:
    if group == "G1":
        return haversine_km(visitor[0], visitor[1], host[0], host[1]) / 1000.0
    dlon = host[1] - visitor[1]
    if group == "G2":
        return abs(dlon) / 15.0
    return max(0.0, dlon) / 15.0   # G3: host is east of the visitor's home, so the visitor travelled east


def design(df: pd.DataFrame, rates: dict, venues: dict, group: str) -> tuple[pd.DataFrame, int]:
    rows, dropped = [], 0
    for idx, (lam, mu, rho) in rates.items():
        r = df.loc[idx]
        host, vis = venues.get(r.home_team_id), venues.get(r.away_team_id)
        if host is None or vis is None:
            dropped += 1
            continue
        rows.append({"idx": idx, "lam": lam, "mu": mu, "rho": rho, "hg": r.hg, "ag": r.ag,
                     "x": feature(group, host, vis)})
    return pd.DataFrame(rows), dropped


def fit(d: pd.DataFrame) -> float:
    x = np.r_[d.x.to_numpy(float), -d.x.to_numpy(float)]
    y = np.r_[d.hg.to_numpy(float), d.ag.to_numpy(float)]
    off = np.log(np.r_[d.lam.to_numpy(), d.mu.to_numpy()])

    def nll(b):
        eta = off + x * b[0]
        loss = -(y @ eta - np.exp(eta).sum()) + RIDGE * b[0] ** 2
        grad = np.array([-(x @ (y - np.exp(eta))) + 2 * RIDGE * b[0]])
        return loss, grad

    return float(minimize(nll, np.zeros(1), jac=True, method="L-BFGS-B").x[0])


def score(d: pd.DataFrame, b: float):
    r0, r1, l0, l1 = [], [], [], []
    for row in d.itertuples():
        a = 0 if row.hg > row.ag else (1 if row.hg == row.ag else 2)
        p0 = probs_from_rates(row.lam, row.mu, row.rho)
        p1 = probs_from_rates(row.lam * np.exp(b * row.x), row.mu * np.exp(-b * row.x), row.rho)
        r0.append(rps(p0, a))
        r1.append(rps(p1, a))
        l0.append(-np.log(max(p0[a], 1e-9)))
        l1.append(-np.log(max(p1[a], 1e-9)))
    return np.array(r0), np.array(r1), np.array(l0), np.array(l1)


def run(df: pd.DataFrame, venues: dict, train: list[str], holdout: str) -> dict:
    out = {}
    base = {s: baseline_rates(df, LEAGUE, s) for s in [*train, holdout]}
    for g in GROUPS:
        parts, dropped = [], 0
        for s in train:
            d, n = design(df, base[s], venues, g)
            parts.append(d)
            dropped += n
        tr = pd.concat(parts)
        b = fit(tr)
        hold, nh = design(df, base[holdout], venues, g)
        r0, r1, l0, l1 = score(hold, b)
        out[g] = {"b": b, "n_train": len(tr), "n_hold": len(hold), "dropped": dropped + nh,
                  "x_mean": float(hold.x.mean()), "x_max": float(hold.x.max()),
                  "rps": (r0.mean(), r1.mean(), ci(r1 - r0)), "ll": (l0.mean(), l1.mean(), ci(l1 - l0))}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", nargs="+", required=True)
    ap.add_argument("--holdout", required=True)
    args = ap.parse_args()
    conn = psycopg2.connect(DSN)
    conn.set_session(readonly=True)
    df = pd.read_sql(Q, conn, params=(LEAGUE,))
    v = pd.read_sql(VENUES_Q, conn)
    conn.close()
    df["date"] = pd.to_datetime(df["date"])
    df["kickoff_utc"] = pd.to_datetime(df["kickoff_utc"], utc=True)
    df[["hxg", "axg"]] = df[["hxg", "axg"]].apply(pd.to_numeric, errors="coerce")
    venues = {int(r.team_id): (float(r.latitude), float(r.longitude)) for r in v.itertuples()}
    names = {"G1": "distance (per 1,000 km)", "G2": "time zone (per hour)", "G3": "eastward (per hour, reported only)"}
    for g, o in run(df, venues, args.train, args.holdout).items():
        (r0, r1, (rlo, rhi)), (l0, l1, (llo, lhi)) = o["rps"], o["ll"]
        print(f"\n{g} {names[g]}: fit on {o['n_train']} matches ({', '.join(args.train)}); "
              f"holdout {args.holdout} {o['n_hold']} matches, {o['dropped']} dropped (no venue)")
        mult = np.exp(o["b"] * o["x_mean"])
        print(f"   b = {o['b']:+.4f} (host rate x{mult:.3f} at the mean holdout x={o['x_mean']:.2f}; "
              f"max x={o['x_max']:.2f})")
        print(f"   RPS {r0:.4f} -> {r1:.4f}  diff {r1 - r0:+.4f}  95% CI [{rlo:+.4f}, {rhi:+.4f}]")
        print(f"   LL  {l0:.4f} -> {l1:.4f}  diff {l1 - l0:+.4f}  95% CI [{llo:+.4f}, {lhi:+.4f}]")


if __name__ == "__main__":
    main()
