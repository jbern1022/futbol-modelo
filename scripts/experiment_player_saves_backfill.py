"""
Effect of the EPL goalkeeper-saves backfill on the live PLAYER_SAVES model.

Pre-registered in docs/EXPERIMENT_REGISTRY.md ("Pre-registration, effect of the EPL goalkeeper-saves backfill on the
live PLAYER_SAVES model", 2026-11-08), committed before this script was run. Read-only: SELECTs only.

A = what the model trained on before the backfill (saves of EPL 2021-22, 2022-23, 2025-26 treated as NULL)
B = saves as they are now. Same features as sql/features.sql (mean of the player's previous 5 rows), same model and
hyperparameters as fit_player_saves_model, scored out of time on two windows with paired bootstrap CIs.

    python scripts/experiment_player_saves_backfill.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "packages", "dixon-coles", "src"))

import numpy as np
import pandas as pd
import psycopg2
from scipy.stats import poisson

from generate_slate import PLAYER_PROPS_LEAGUES, lgb

BACKFILLED = {"EPL": {"2021-22", "2022-23", "2025-26"}}
FEATS = ["p_saves_r5", "p_minutes_r5", "shots_against_r5", "corners_against_r5"]
W1_START = pd.Timestamp("2026-08-01", tz="UTC")
W2_START = pd.Timestamp("2026-01-01", tz="UTC")

Q = """
SELECT pms.match_id, pms.player_id, pms.team_id, m.kickoff_utc AS kickoff, pms.minutes, pms.saves,
       l.code AS league, s.label AS season, p.position,
       tf.shots_against_r5, tf.corners_against_r5,
       pf.p_saves_r5 AS live_p_saves_r5, pf.p_minutes_r5 AS live_p_minutes_r5
FROM futbol.player_match_stats pms
JOIN futbol.players p ON p.player_id = pms.player_id
JOIN futbol.matches m ON m.match_id = pms.match_id
JOIN futbol.seasons s ON s.season_id = m.season_id
JOIN futbol.leagues l ON l.league_id = s.league_id
LEFT JOIN futbol.team_match_features tf ON tf.match_id = pms.match_id AND tf.team_id = pms.team_id
LEFT JOIN futbol.player_match_features pf ON pf.match_id = pms.match_id AND pf.player_id = pms.player_id
WHERE m.status = 'final' AND l.code = ANY(%s) AND p.position = 'G'
"""


def rolling_prev5(df: pd.DataFrame, col: str) -> pd.Series:
    """Mean of the previous five rows of the same player, NULLs skipped, NaN if none (sql/features.sql w5)."""
    g = df.sort_values(["player_id", "kickoff", "match_id"]).groupby("player_id", sort=False)[col]
    return g.transform(lambda s: s.shift(1).rolling(5, min_periods=1).mean()).reindex(df.index)


def build(df: pd.DataFrame, saves: pd.Series) -> pd.DataFrame:
    d = df.assign(saves_arm=saves)
    d["p_saves_r5"] = rolling_prev5(d, "saves_arm")
    d["p_minutes_r5"] = rolling_prev5(d.assign(minutes=pd.to_numeric(d.minutes, errors="coerce")), "minutes")
    return d


def usable(d: pd.DataFrame) -> pd.DataFrame:
    x = d[(d.minutes >= 45) & d.saves_arm.notna()].copy()
    x[FEATS] = x[FEATS].apply(pd.to_numeric, errors="coerce")
    return x.dropna(subset=FEATS)


def fit(train: pd.DataFrame):
    m = lgb.LGBMRegressor(objective="poisson", n_estimators=300, learning_rate=0.03, num_leaves=20,
                          min_child_samples=25, verbose=-1)
    return m.fit(train[FEATS], train["saves_arm"])


def boot(diff: np.ndarray, groups: np.ndarray, n: int = 2000, seed: int = 0):
    rng = np.random.default_rng(seed)
    u, inv = np.unique(groups, return_inverse=True)
    sums = np.bincount(inv, weights=diff, minlength=len(u))
    cnt = np.bincount(inv, minlength=len(u)).astype(float)
    w = rng.multinomial(len(u), np.full(len(u), 1 / len(u)), size=n)
    b = (w @ sums) / (w @ cnt)
    return float(diff.mean()), float(np.percentile(b, 2.5)), float(np.percentile(b, 97.5))


def ll(y, mu):
    return -poisson.logpmf(y, np.maximum(mu, 0.05))


def window(a: pd.DataFrame, b: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp | None, label: str,
           exclude_backfilled: bool) -> dict:
    ta, tb = a[a.kickoff < start], b[b.kickoff < start]
    ma, mb = fit(ta), fit(tb)
    key = ["match_id", "player_id"]
    sa = a[(a.kickoff >= start) & (a.kickoff < end if end is not None else True)]
    sb = b[(b.kickoff >= start) & (b.kickoff < end if end is not None else True)]
    t = sa.merge(sb, on=key, suffixes=("_a", "_b"))
    if exclude_backfilled:
        t = t[~t.apply(lambda r: r["season_a"] in BACKFILLED.get(r["league_a"], ()), axis=1)]
    mua = ma.predict(t[[f + "_a" for f in FEATS]].rename(columns=lambda c: c[:-2]))
    mub = mb.predict(t[[f + "_b" for f in FEATS]].rename(columns=lambda c: c[:-2]))
    y = t["saves_arm_b"].to_numpy(float)
    gain = ll(y, mua) - ll(y, mub)         # positive = B better
    mean, lo, hi = boot(gain, t["match_id"].to_numpy())
    return {"label": label, "n_test": len(t), "n_matches": t.match_id.nunique(), "train_a": len(ta), "train_b": len(tb),
            "ll_a": float(ll(y, mua).mean()), "ll_b": float(ll(y, mub).mean()), "gain": (mean, lo, hi),
            "actual": float(y.mean()), "pred_a": float(mua.mean()), "pred_b": float(mub.mean()),
            "by_league": t.assign(g=gain).groupby("league_a").g.agg(["size", "mean"]).round(4).to_dict("index")}


def main() -> None:
    if lgb is None:
        raise SystemExit("lightgbm not installed")
    conn = psycopg2.connect(os.environ.get("FUTBOL_DSN", "host=futbol-db dbname=futbol user=futbol"))
    conn.set_session(readonly=True)
    df = pd.read_sql(Q, conn, params=(list(PLAYER_PROPS_LEAGUES),))
    conn.close()
    df["kickoff"] = pd.to_datetime(df["kickoff"], utc=True)
    df = df.reset_index(drop=True)
    masked = df.apply(lambda r: r["season"] in BACKFILLED.get(r["league"], ()), axis=1)
    print(f"{len(df)} goalkeeper-match rows; {int(masked.sum())} in the backfilled EPL seasons "
          f"({int((masked & df.saves.notna()).sum())} with saves now)")

    a_all = build(df, df.saves.where(~masked))
    b_all = build(df, df.saves)

    # Validation: arm A is "the data as it was", so its features must equal the live table (built last night).
    v = a_all.dropna(subset=["live_p_saves_r5"])
    same = np.isclose(v.p_saves_r5.fillna(-1), pd.to_numeric(v.live_p_saves_r5), atol=1e-6)
    v2 = a_all[a_all.live_p_saves_r5.isna()]
    print(f"feature check vs live player_match_features: p_saves_r5 equal on {same.mean():.4f} of {len(v)} rows with a "
          f"live value; {int(v2.p_saves_r5.notna().sum())} rows where I compute a value and live has none")
    mm = np.isclose(a_all.p_minutes_r5.fillna(-1), pd.to_numeric(a_all.live_p_minutes_r5).fillna(-1), atol=1e-6)
    print(f"                                             p_minutes_r5 equal on {mm.mean():.4f} of {len(a_all)} rows")

    a, b = usable(a_all), usable(b_all)
    print(f"usable rows (>=45 min, saves, complete features): A {len(a)}, B {len(b)}, "
          f"B adds {len(b) - len(a)} ({len(b) / len(a) - 1:+.1%})")
    for r in (window(a, b, W1_START, None, "W1 live period (kickoff >= 2026-08-01)", False),
              window(a, b, W2_START, W1_START, "W2 2026-01-01..2026-07-31, backfilled EPL rows excluded", True)):
        g = r["gain"]
        print(f"\n{r['label']}: {r['n_test']} goalkeeper-matches in {r['n_matches']} matches; "
              f"train rows A {r['train_a']}, B {r['train_b']}")
        print(f"   Poisson log loss A {r['ll_a']:.4f}  B {r['ll_b']:.4f}   "
              f"A minus B {g[0]:+.4f}  95% [{g[1]:+.4f}, {g[2]:+.4f}]")
        print(f"   mean saves actual {r['actual']:.3f}  predicted A {r['pred_a']:.3f}  B {r['pred_b']:.3f}")
        print(f"   by league (n, mean A minus B): {r['by_league']}")
        acceptable = -g[1] < 0.005   # upper bound of (B minus A) = -lower bound of (A minus B)
        better = g[1] > 0
        print(f"   registered: B acceptable (upper bound of B-A < +0.005): {acceptable}; B clearly better: {better}")


if __name__ == "__main__":
    main()
