"""
The real Phase G slate generator. Finds an upcoming fixture, fits the
validated models (Dixon-Coles always; corners/SOT/player-props for
leagues with data coverage), computes live "current form", and writes
a genuine pre-kickoff slate through the immutable ledger.

    python scripts/generate_slate.py --league MLS --home Arsenal --away Chelsea

Player-level markets (goals, saves) run for MLS, EPL, Serie A, and La
Liga -- see PLAYER_PROPS_LEAGUES below. La Liga's historical backfill
(5 seasons via API-Football --primary, since its FBref player-stats
scrape was never run) landed 2026-09-21: 43,194 qualifying
player-match rows (minutes >= 45), ahead of EPL's 26,659 and Serie
A's 1,146 -- comfortably past the bar those two already cleared live.
"""
import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
# dixon_coles now lives in its own standalone package (packages/dixon-coles)
# -- see that package's README for why.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "packages", "dixon-coles", "src"))

import numpy as np
import pandas as pd
import psycopg2
from scipy.stats import poisson
from sklearn.isotonic import IsotonicRegression
from sklearn.model_selection import KFold

from dixon_coles import DixonColes, derive_markets
from ingestion.api_football import _session as api_football_session, fetch_and_store_injuries
from models.dc_settings import dc_fit_settings
from models.xg_blend import BlendedDixonColes, rating_model_choice
from ops.pipeline_run import record_model_version_history
from predictions.slate_window import SLATE_WINDOW_DAYS, has_live_slate
from predictions.generator import (Inference, build_slate, log_degenerate_candidates,
                                   persist_slate, TARGET_BAND)
from predictions.snapshot import build_dc_snapshot, build_snapshot, record_snapshots

log = logging.getLogger(__name__)

# Emission threshold for CORNERS/SOT candidates in build_props_inferences()
# below -- distinct from generator.TARGET_BAND, which ranks/selects among
# already-emitted candidates across every market. This one decides whether
# a raw model line is confident enough to become a candidate at all; it's
# deliberately wider than TARGET_BAND to leave build_slate() something to
# rank. Named here (rather than left as bare literals) so the two bands
# can't silently drift apart without it being visible in a diff.
PROPS_OVER_BAND = (0.55, 0.80)
PROPS_UNDER_BAND = (0.20, 0.45)

lgb: Any
try:
    import lightgbm as lgb
except ImportError:
    lgb = None

DSN = os.environ.get("FUTBOL_DSN", "host=futbol-db dbname=futbol user=futbol")
_PROPS_SNAPSHOT_TAG = "props-v1"  # bump with fit_props_model / feature changes

PROPS_LEAGUES = {"EPL", "SERIE_A", "MLS", "LA_LIGA"}

# CORNERS also covers the Bundesliga (2026-10-15 registry entries "Pre-registration"
# and "Result, Bundesliga CORNERS and SOT props": passed skill, calibration and
# non-inferiority). SOT did not pass and stays on PROPS_LEAGUES; CARDS has its own set.
# The league sets are the training pool as well as the eligibility list, so this
# also adds Bundesliga rows to the pooled CORNERS model (test B: no harm, a small gain).
CORNERS_LEAGUES = PROPS_LEAGUES | {"BUNDESLIGA"}

# CARDS is EPL/SERIE_A only -- both the team-level yellows/fouls/reds
# features and referee_avg_cards_r10 (see sql/features.sql) were only
# validated for these two leagues (scripts/train_props.py's own
# --league choices never included MLS/LA_LIGA for CARDS), and
# referee_match_features has zero coverage for those leagues' matches.
CARDS_LEAGUES = {"EPL", "SERIE_A"}

PROPS_MARKETS: dict[str, dict[str, Any]] = {
    "CORNERS": {"target_col": "corners", "lines": [3.5, 4.5, 5.5, 6.5],
                "leagues": CORNERS_LEAGUES, "label": "Corners",
                "features": ["corners_for_r5", "corners_against_r5", "shots_for_r5",
                            "shots_against_r5", "xg_for_r5", "xg_against_r5",
                            "rest_days", "is_home"]},
    # MLS is paused for SOT (Todoist 6hmV8gr2VhFrWGh7, registry 2026-10-15 "Result, an xG-free
    # props model for MLS"): the pooled model never trains on MLS (no xG, so the dropna() in
    # fit_props_model removes every MLS row) yet scored MLS with xG missing, under-predicting
    # MLS shots on target by 11% to 16% with calibration off by 12 to 15 points. MLS was
    # never in the training set, so removing it here changes no other league's model.
    "SOT": {"target_col": "shots_on_target", "lines": [2.5, 3.5, 4.5, 5.5],
            "leagues": PROPS_LEAGUES - {"MLS"}, "label": "Shots on Target",
            "features": ["sot_for_r5", "sot_against_r5", "shots_for_r5",
                        "shots_against_r5", "xg_for_r5", "xg_against_r5",
                        "rest_days", "is_home"]},
    # referee_avg_cards_r10: leakage-safe at TRAINING time (the true
    # historical referee is known for every past match), but the real
    # referee for an upcoming fixture is essentially never known at
    # slate-generation time -- verified live 2026-09-22: every
    # currently-scheduled EPL/SERIE_A fixture within the 21-45 day
    # generation window has referee=NULL (API-Football doesn't assign
    # one that far out), and a fixture only ever gets slated once, so
    # "wait until it's known" isn't compatible with this architecture
    # without a bigger timing change. generate_for_fixture() falls back
    # to fit_props_model's league-wide average (meta["referee_fallback"])
    # for every live CARDS prediction -- a real, explicit, weaker
    # version of what train_props.py backtested with perfect hindsight,
    # not the same result. See Todoist for the full tradeoff discussion.
    "CARDS": {"target_col": "yellows", "lines": [1.5, 2.5, 3.5],
              "leagues": CARDS_LEAGUES, "label": "Cards",
              "features": ["yellows_for_r5", "fouls_for_r5", "reds_for_r5",
                          "rest_days", "is_home", "referee_avg_cards_r10"]},
}

# Historically diverged from PROPS_LEAGUES while La Liga lacked
# player_match_stats coverage (see module docstring) -- kept as a
# separate set rather than merged back into one, in case the two ever
# diverge again for a different reason.
PLAYER_PROPS_LEAGUES = {"EPL", "SERIE_A", "MLS", "LA_LIGA"}


def find_fixture(cur, league: str, home: str, away: str) -> tuple | None:
    cur.execute(
        """SELECT m.match_id, m.kickoff_utc, m.status, m.home_team_id, m.away_team_id
           FROM futbol.matches m
           JOIN futbol.teams th ON th.team_id = m.home_team_id
           JOIN futbol.teams ta ON ta.team_id = m.away_team_id
           JOIN futbol.seasons s ON s.season_id = m.season_id
           JOIN futbol.leagues l ON l.league_id = s.league_id
           WHERE l.code = %s AND th.name = %s AND ta.name = %s
           ORDER BY m.kickoff_utc DESC LIMIT 1""",
        (league, home, away))
    return cur.fetchone()


def fit_dixon_coles(cur, league: str) -> tuple[DixonColes, dict]:
    """Goals Dixon-Coles, blended 50/50 with xG ratings for leagues that
    have xG (ADR-016). Returns a DixonColes either way, so every caller
    (slates, final pass, live poller) is unchanged."""
    cur.execute(
        """SELECT m.kickoff_utc::date AS date, th.name AS home, ta.name AS away,
                  m.home_score AS hg, m.away_score AS ag, h.xg AS hxg, a.xg AS axg, m.kickoff_utc AS kickoff
           FROM futbol.matches m
           JOIN futbol.teams th ON th.team_id = m.home_team_id
           JOIN futbol.teams ta ON ta.team_id = m.away_team_id
           JOIN futbol.seasons s ON s.season_id = m.season_id
           JOIN futbol.leagues l ON l.league_id = s.league_id
           LEFT JOIN futbol.team_match_stats h ON h.match_id = m.match_id AND h.team_id = m.home_team_id
           LEFT JOIN futbol.team_match_stats a ON a.match_id = m.match_id AND a.team_id = m.away_team_id
           WHERE l.code = %s AND m.status = 'final'
           ORDER BY m.kickoff_utc""", (league,))
    rows = cur.fetchall()
    df = pd.DataFrame(rows, columns=["date", "home", "away", "hg", "ag", "hxg", "axg", "kickoff"])
    df["date"] = pd.to_datetime(df["date"])
    df[["hxg", "axg"]] = df[["hxg", "axg"]].apply(pd.to_numeric, errors="coerce")
    xi, reg = dc_fit_settings(len(df))
    choice = rating_model_choice(league, df["hxg"], df["axg"])
    blend = choice["xg_blend_weight"] > 0
    dc: DixonColes = (BlendedDixonColes.fit(df, xi=xi, reg=reg) if blend
                      else DixonColes(xi=xi).fit(df[["date", "home", "away", "hg", "ag"]], reg=reg))
    meta = {
        "xi": xi, "reg": reg, "n_matches": len(df),
        "xg_blend_weight": choice["xg_blend_weight"],
        "rating_model": choice["model"], "n_with_xg": choice["n_with_xg"],
        # Freshest final match in the fit window, for the point-in-time snapshot.
        "inputs_through": (df["kickoff"].max().to_pydatetime() if len(df) else None),
        "training_window": (f"{df['date'].min().date()}..{df['date'].max().date()}"
                            if len(df) else None),
    }
    return dc, meta


def current_form(cur, team_id: int, kickoff: datetime, meta_out: dict | None = None) -> dict:
    kickoff_aware = kickoff if kickoff.tzinfo else kickoff.replace(tzinfo=timezone.utc)
    cur.execute(
        """SELECT tms.corners, tms.shots, tms.shots_on_target, tms.xg,
                  tms.fouls, tms.yellows, tms.reds,
                  o.corners AS corners_c, o.shots AS shots_c,
                  o.shots_on_target AS sot_c, o.xg AS xg_c, m.kickoff_utc
           FROM futbol.team_match_stats tms
           JOIN futbol.matches m ON m.match_id = tms.match_id
           JOIN futbol.team_match_stats o
             ON o.match_id = tms.match_id AND o.team_id <> tms.team_id
           WHERE tms.team_id = %s AND m.status = 'final'
             AND m.kickoff_utc BETWEEN %s AND %s
           ORDER BY m.kickoff_utc DESC LIMIT 5""",
        (team_id, kickoff_aware - timedelta(days=90), kickoff_aware))
    rows = cur.fetchall()
    # Fewer than 3 games inside the 90-day window means either preseason
    # or too far removed from a squad rebuild to call it "current form" --
    # return empty (candidate generation skips this team/market) rather
    # than silently averaging stale games from months ago.
    if len(rows) < 3:
        return {}
    cols = ["corners", "shots", "sot", "xg", "fouls", "yellows", "reds",
            "corners_c", "shots_c", "sot_c", "xg_c", "kickoff"]
    df = pd.DataFrame(rows, columns=cols)
    numeric_cols = [c for c in cols if c != "kickoff"]
    df[numeric_cols] = df[numeric_cols].apply(pd.to_numeric, errors="coerce")
    last_kickoff = df["kickoff"].max()
    rest_days = (pd.to_datetime(kickoff) - pd.to_datetime(last_kickoff)).days
    if meta_out is not None:  # freshness of the inputs, for the point-in-time snapshot
        meta_out.update(inputs_through=last_kickoff, n_games=len(rows), window_days=90)
    return {
        "corners_for_r5": df["corners"].mean(), "corners_against_r5": df["corners_c"].mean(),
        "shots_for_r5": df["shots"].mean(), "shots_against_r5": df["shots_c"].mean(),
        "sot_for_r5": df["sot"].mean(), "sot_against_r5": df["sot_c"].mean(),
        "xg_for_r5": df["xg"].mean(), "xg_against_r5": df["xg_c"].mean(),
        "fouls_for_r5": df["fouls"].mean(), "yellows_for_r5": df["yellows"].mean(),
        "reds_for_r5": df["reds"].mean(),
        "rest_days": max(rest_days, 1),
    }


def fit_props_model(cur, market: str) -> tuple[Any, list[str], dict, dict]:
    spec = PROPS_MARKETS[market]
    features = spec["features"]
    # referee_avg_cards_r10 lives on referee_match_features (a per-MATCH
    # table), not team_match_features (per-team) -- see sql/features.sql.
    feature_cols = ", ".join(
        "rmf.referee_avg_cards_r10" if c == "referee_avg_cards_r10" else f"f.{c}"
        for c in features)
    # n_prior >= 5: a team with 1-2 prior matches gets a "rolling 5" average
    # that's really just those 1-2 games, fed to the model as if it were a
    # full window. Extends ADR-007's small-sample honesty threshold (used
    # elsewhere for UI disclaimers) down into training data itself.
    cur.execute(
        f"""SELECT {feature_cols}, tms.{spec['target_col']} AS y
            FROM futbol.team_match_features f
            JOIN futbol.matches m ON m.match_id = f.match_id
            JOIN futbol.seasons s ON s.season_id = m.season_id
            JOIN futbol.leagues l ON l.league_id = s.league_id
            JOIN futbol.team_match_stats tms
              ON tms.match_id = f.match_id AND tms.team_id = f.team_id
            LEFT JOIN futbol.referee_match_features rmf ON rmf.match_id = f.match_id
            WHERE l.code = ANY(%s) AND tms.{spec['target_col']} IS NOT NULL
              AND f.n_prior >= 5""",
        (list(spec["leagues"]),))
    rows = cur.fetchall()
    df = pd.DataFrame(rows, columns=features + ["y"])
    df = df.apply(pd.to_numeric, errors="coerce")
    # The league-wide average of this training set's referee_avg_cards_r10
    # -- the fallback build_props_inferences uses for CARDS live, since the
    # real assigned referee is essentially never known at slate-generation
    # time (see PROPS_MARKETS["CARDS"]'s comment). Computed BEFORE dropna()
    # so it reflects the full training population, not just rows that also
    # happened to have every other feature present.
    referee_fallback = (float(df["referee_avg_cards_r10"].mean())
                        if "referee_avg_cards_r10" in df.columns else None)
    df = df.dropna()
    df["is_home"] = df["is_home"].astype(int)

    # Out-of-fold isotonic calibration (5-fold), matching the standalone
    # validation in scripts/train_props_corners.py that confirmed
    # overconfidence at the high-probability tail. The live pipeline
    # trains fresh every run (no saved model file), so calibration must
    # also be refit fresh every run using the same OOF approach -- a
    # calibrator fit on in-sample predictions would just relearn the
    # model's own overconfidence rather than correct it.
    calibrators = {}
    kf = KFold(n_splits=5, shuffle=True, random_state=42)
    oof_mu = np.zeros(len(df))
    for train_idx, val_idx in kf.split(df):
        fold_model = lgb.LGBMRegressor(objective="poisson", n_estimators=300,
                                       learning_rate=0.03, num_leaves=20,
                                       min_child_samples=30, subsample=0.8,
                                       colsample_bytree=0.8, verbose=-1)
        fold_model.fit(df[features].iloc[train_idx], df["y"].iloc[train_idx])
        oof_mu[val_idx] = np.maximum(
            fold_model.predict(df[features].iloc[val_idx]), 0.05)

    for line in spec["lines"]:
        raw_p = 1 - poisson.cdf(np.floor(line), oof_mu)
        actual = (df["y"].values > line).astype(int)
        iso = IsotonicRegression(out_of_bounds="clip", y_min=0.01, y_max=0.99)
        iso.fit(raw_p, actual)
        calibrators[line] = iso

    hyperparams = {"objective": "poisson", "n_estimators": 300, "learning_rate": 0.03,
                   "num_leaves": 20, "min_child_samples": 30, "subsample": 0.8,
                   "colsample_bytree": 0.8}
    meta = {
        "features": features, "hyperparams": hyperparams,
        "n_rows": len(df), "oof_mae": round(float(np.mean(np.abs(oof_mu - df["y"].values))), 4),
        "referee_fallback": referee_fallback,
    }

    model = lgb.LGBMRegressor(verbose=-1, **hyperparams)
    model.fit(df[features], df["y"])
    return model, features, calibrators, meta


def top_feature_impacts(model: Any, row: pd.DataFrame, feat_cols: list[str],
                        n: int = 3) -> dict[str, float]:
    """LightGBM's native pred_contrib -- per-feature SHAP-style contribution
    to the model's raw prediction (log-rate space for these poisson-
    objective models, not the final probability). Cheap: reuses the
    already-fitted booster, no separate `shap` dependency. Returns only
    the top-n by |contribution| so the "why" panel doesn't overwhelm.
    Contributions plus the trailing bias term sum to the raw margin --
    keep only the feature columns (drop that last bias entry)."""
    contrib = model.predict(row[feat_cols], pred_contrib=True)[0][:-1]
    ranked = sorted(zip(feat_cols, contrib), key=lambda kv: abs(kv[1]), reverse=True)
    return {f"impact_{k}": round(float(v), 4) for k, v in ranked[:n]}


def build_props_inferences(model: Any, features: dict, is_home: bool, team_id: int,
                           market: str, team_name: str, calibrators: dict) -> list[Inference]:
    spec = PROPS_MARKETS[market]
    feat_cols = spec["features"]
    row = pd.DataFrame([{**features, "is_home": int(is_home)}])
    mu = max(model.predict(row[feat_cols])[0], 0.05)
    impacts = top_feature_impacts(model, row, feat_cols)
    out = []
    market_label = spec["label"]
    for line in spec["lines"]:
        raw_p = float(1 - poisson.cdf(np.floor(line), mu))
        calibrator = calibrators.get(line)
        p = float(calibrator.predict([raw_p])[0]) if calibrator is not None else raw_p
        if PROPS_OVER_BAND[0] <= p <= PROPS_OVER_BAND[1]:
            side, stated_p = "over", p
        elif PROPS_UNDER_BAND[0] <= p <= PROPS_UNDER_BAND[1]:
            # Low P(over) is a genuine high-confidence P(under) claim, not a
            # weak "over" one -- flip it so the ledger actually gets
            # under-side calibration support instead of never emitting it.
            side, stated_p = "under", 1 - p
        else:
            continue
        out.append(Inference(
            market=market, statement=f"{team_name} — {market_label} {side} {line}",
            line=line, side=side, probability=round(stated_p, 5),
            subject_team_id=team_id, context={**features, **impacts}))
    return out


def player_goals_form(cur, player_id: int) -> dict:
    cur.execute(
        """SELECT pms.shots, pms.minutes, pms.goals, pms.key_passes
           FROM futbol.player_match_stats pms
           JOIN futbol.matches m ON m.match_id = pms.match_id
           WHERE pms.player_id = %s AND m.status = 'final' AND pms.minutes >= 30
           ORDER BY m.kickoff_utc DESC LIMIT 10""", (player_id,))
    rows = cur.fetchall()
    if len(rows) < 3:
        return {}
    df = pd.DataFrame(rows, columns=["shots", "minutes", "goals", "key_passes"])
    df = df.apply(pd.to_numeric, errors="coerce")
    return {
        "p_shots_r5": df["shots"].head(5).mean(),
        "p_minutes_r5": df["minutes"].head(5).mean(),
        "p_goals_r10": df["goals"].mean(),
        "p_key_passes_r5": df["key_passes"].head(5).mean(),
    }


def top_goal_threats(cur, team_id: int, n: int = 2) -> list:
    cur.execute(
        """SELECT p.player_id, p.full_name, AVG(pms.shots) AS avg_shots
           FROM futbol.player_match_stats pms
           JOIN futbol.matches m ON m.match_id = pms.match_id
           JOIN futbol.players p ON p.player_id = pms.player_id
           WHERE pms.team_id = %s AND m.status = 'final' AND pms.minutes >= 45
             AND p.position IN ('F', 'M') AND m.kickoff_utc > now() - interval '90 days'
           GROUP BY p.player_id, p.full_name
           HAVING COUNT(*) >= 3
           ORDER BY avg_shots DESC LIMIT %s""", (team_id, n))
    return [(pid, name) for pid, name, _ in cur.fetchall()]


def likely_goalkeeper(cur, team_id: int) -> tuple[int, str] | None:
    cur.execute(
        """SELECT p.player_id, p.full_name, MAX(m.kickoff_utc) AS last_played
           FROM futbol.player_match_stats pms
           JOIN futbol.matches m ON m.match_id = pms.match_id
           JOIN futbol.players p ON p.player_id = pms.player_id
           WHERE pms.team_id = %s AND m.status = 'final' AND p.position = 'G'
             AND pms.minutes >= 45
           GROUP BY p.player_id, p.full_name
           ORDER BY last_played DESC LIMIT 1""", (team_id,))
    row = cur.fetchone()
    return (row[0], row[1]) if row else None


def fit_player_goals_model(cur) -> tuple[Any, list[str], dict]:
    # absence_rate_r10: same structural problem as CARDS'
    # referee_avg_cards_r10 (see PROPS_MARKETS["CARDS"]'s comment) --
    # trailing rotation/absence rate joined leakage-safe as-of, real
    # per-player fallback (not just a population average) resolved at
    # inference time by resolve_absence_feature() below.
    features = ["p_shots_r5", "p_minutes_r5", "p_goals_r10", "p_key_passes_r5",
               "absence_rate_r10"]
    cur.execute(
        """SELECT f.p_shots_r5, f.p_minutes_r5, f.p_goals_r10, f.p_key_passes_r5,
                  pif.absence_rate_r10, pms.goals
           FROM futbol.player_match_features f
           JOIN futbol.matches m ON m.match_id = f.match_id
           JOIN futbol.player_match_stats pms
             ON pms.match_id = f.match_id AND pms.player_id = f.player_id
           LEFT JOIN futbol.player_injury_features pif
             ON pif.match_id = f.match_id AND pif.player_id = f.player_id
           JOIN futbol.seasons s ON s.season_id = m.season_id
           JOIN futbol.leagues l ON l.league_id = s.league_id
           WHERE l.code = ANY(%s) AND pms.minutes >= 45""",
        (list(PLAYER_PROPS_LEAGUES),))
    rows = cur.fetchall()
    df = pd.DataFrame(rows, columns=features + ["goals"])
    df = df.apply(pd.to_numeric, errors="coerce")
    absence_fallback = float(df["absence_rate_r10"].mean())
    df = df.dropna()
    model = lgb.LGBMRegressor(objective="poisson", n_estimators=300, learning_rate=0.03,
                              num_leaves=20, min_child_samples=30, verbose=-1)
    model.fit(df[features], df["goals"])
    return model, features, {"absence_fallback": absence_fallback}


def fit_player_saves_model(cur) -> tuple[Any, list[str]]:
    # absence_rate_r10 deliberately NOT included here -- backtested
    # 2026-09-29 (scripts/train_props_saves.py, MLS, season holdout):
    # a -0.12% log-loss REGRESSION on n=737 held-out goalkeeper-match
    # rows, unlike PLAYER_GOALS' +0.33% improvement on the same feature.
    # Honest "doesn't clear the bar" result (see EXPERIMENT_REGISTRY.md)
    # -- goalkeeper sample is much smaller than outfield players
    # (~750 vs ~6300 held-out rows), so this may just be too little
    # data to tell rather than a real negative effect, same as the
    # 1X2/TOTAL_GOALS calibration question elsewhere in this codebase.
    # Not wired in until it actually beats baseline.
    features = ["p_saves_r5", "p_minutes_r5", "shots_against_r5", "corners_against_r5"]
    cur.execute(
        """SELECT pf.p_saves_r5, pf.p_minutes_r5, tf.shots_against_r5, tf.corners_against_r5,
                  pms.saves
           FROM futbol.player_match_features pf
           JOIN futbol.matches m ON m.match_id = pf.match_id
           JOIN futbol.players p ON p.player_id = pf.player_id
           JOIN futbol.player_match_stats pms
             ON pms.match_id = pf.match_id AND pms.player_id = pf.player_id
           JOIN futbol.team_match_features tf
             ON tf.match_id = pf.match_id AND tf.team_id = pf.team_id
           JOIN futbol.seasons s ON s.season_id = m.season_id
           JOIN futbol.leagues l ON l.league_id = s.league_id
           WHERE l.code = ANY(%s) AND p.position = 'G' AND pms.minutes >= 45
             AND pms.saves IS NOT NULL""",
        (list(PLAYER_PROPS_LEAGUES),))
    rows = cur.fetchall()
    df = pd.DataFrame(rows, columns=features + ["saves"])
    df = df.apply(pd.to_numeric, errors="coerce").dropna()
    model = lgb.LGBMRegressor(objective="poisson", n_estimators=300, learning_rate=0.03,
                              num_leaves=20, min_child_samples=25, verbose=-1)
    model.fit(df[features], df["saves"])
    return model, features


# Real status polled close to kickoff (see generate_final_pass_for_fixture)
# maps to a stronger/weaker version of the same 0..1 absence-rate scale
# the model trained on -- 'out' at the scale's ceiling, 'questionable'
# at its midpoint (genuine uncertainty, not a hard absence).
_LIVE_ABSENCE_VALUE = {"out": 1.0, "questionable": 0.5}


def player_absence_prior(cur, player_id: int) -> float | None:
    """This specific player's own most recent trailing absence rate --
    a real, per-player fallback, stronger than CARDS' population-wide
    referee_fallback since (unlike an unknown future referee) the
    player is already known at slate-generation time."""
    cur.execute(
        """SELECT absence_rate_r10 FROM futbol.player_injury_features
           WHERE player_id = %s ORDER BY kickoff_utc DESC LIMIT 1""", (player_id,))
    row = cur.fetchone()
    return float(row[0]) if row and row[0] is not None else None


def resolve_absence_feature(cur, match_id: int, player_id: int,
                            population_fallback: float | None) -> float:
    """
    Three tiers, most-informed first:
    1. A real, freshly-polled status for THIS fixture (player_injuries)
       -- only reliably present close to kickoff, written by
       generate_final_pass_for_fixture()'s own /injuries poll.
    2. This player's own trailing absence_rate_r10 (player_absence_prior)
       -- what every early slate generation actually uses in practice,
       since #1 is essentially never populated 21-45 days out (same
       timing gap as CARDS' referee -- see PROPS_MARKETS["CARDS"]).
    3. The training population's average (fit_player_goals_model's
       absence_fallback) -- last resort for a brand-new player with no
       rolling window yet. Only called for PLAYER_GOALS -- PLAYER_SAVES
       doesn't use absence_rate_r10 at all (see fit_player_saves_model).
    """
    cur.execute(
        """SELECT status FROM futbol.player_injuries
           WHERE match_id = %s AND player_id = %s""", (match_id, player_id))
    row = cur.fetchone()
    if row:
        return _LIVE_ABSENCE_VALUE.get(row[0], 0.5)
    personal = player_absence_prior(cur, player_id)
    if personal is not None:
        return personal
    return population_fallback if population_fallback is not None else 0.0


def build_player_goal_inference(model: Any, features_list: list[str], form: dict,
                                player_id: int, player_name: str) -> Inference | None:
    row = pd.DataFrame([form])
    mu = max(model.predict(row[features_list])[0], 0.02)
    p = float(1 - poisson.cdf(0, mu))
    if not (0.15 <= p <= 0.60):
        return None
    impacts = top_feature_impacts(model, row, features_list)
    return Inference(market="PLAYER_GOALS", statement=f"{player_name} to score",
                     line=0.5, side="over", probability=round(p, 5),
                     subject_player_id=player_id, context={**form, **impacts})


def build_player_saves_inference(model: Any, features_list: list[str], form: dict,
                                 player_id: int, player_name: str,
                                 line: float = 3.5) -> Inference | None:
    row = pd.DataFrame([form])
    mu = max(model.predict(row[features_list])[0], 0.1)
    p = float(1 - poisson.cdf(np.floor(line), mu))
    if not (0.20 <= p <= 0.80):
        return None
    impacts = top_feature_impacts(model, row, features_list)
    return Inference(market="PLAYER_SAVES", statement=f"{player_name} over {line} saves",
                     line=line, side="over", probability=round(p, 5),
                     subject_player_id=player_id, context={**form, **impacts})


def build_player_props_candidates(cur, match_id: int, kickoff: datetime,
                                  home_id: int, away_id: int) -> list[Inference]:
    """
    Shared by the original slate (generate_for_fixture) and the
    close-to-kickoff final pass (generate_final_pass_for_fixture) --
    same candidate players (top_goal_threats/likely_goalkeeper), same
    models, the only difference is which player_injuries data
    resolve_absence_feature() finds already fetched for this match_id
    when each caller runs. PLAYER_SAVES doesn't use absence_rate_r10 at
    all (backtested regression, see fit_player_saves_model's comment) --
    still worth including in the final pass for its OTHER features
    (fresh current_form), just gets no benefit from the injuries poll.
    """
    goals_model, goals_feats, goals_meta = fit_player_goals_model(cur)
    saves_model, saves_feats = fit_player_saves_model(cur)

    candidates: list[Inference] = []
    for tid in (home_id, away_id):
        for pid, pname in top_goal_threats(cur, tid, n=2):
            form = player_goals_form(cur, pid)
            if form:
                form["absence_rate_r10"] = resolve_absence_feature(
                    cur, match_id, pid, goals_meta["absence_fallback"])
                inf = build_player_goal_inference(goals_model, goals_feats, form, pid, pname)
                if inf:
                    candidates.append(inf)

        gk = likely_goalkeeper(cur, tid)
        if gk:
            pid, pname = gk
            cur.execute(
                """SELECT pms.saves, pms.minutes
                   FROM futbol.player_match_stats pms
                   JOIN futbol.matches m ON m.match_id = pms.match_id
                   WHERE pms.player_id = %s AND m.status='final'
                     AND pms.minutes >= 45
                   ORDER BY m.kickoff_utc DESC LIMIT 5""", (pid,))
            srows = cur.fetchall()
            if len(srows) >= 3:
                sdf = pd.DataFrame(srows, columns=["saves", "minutes"])
                sdf = sdf.apply(pd.to_numeric, errors="coerce")
                team_form = current_form(cur, tid, kickoff)
                if team_form:
                    save_form = {
                        "p_saves_r5": sdf["saves"].mean(),
                        "p_minutes_r5": sdf["minutes"].mean(),
                        "shots_against_r5": team_form["shots_against_r5"],
                        "corners_against_r5": team_form.get("corners_against_r5"),
                    }
                    if save_form["corners_against_r5"] is not None:
                        inf = build_player_saves_inference(
                            saves_model, saves_feats, save_form, pid, pname)
                        if inf:
                            candidates.append(inf)
    return candidates


def generate_final_pass_for_fixture(conn, cur, league: str, home: str, away: str,
                                    match_id: int, kickoff: datetime,
                                    home_id: int, away_id: int,
                                    verbose: bool = True) -> int | None:
    """
    ADR-010: a SECOND, close-to-kickoff pass for PLAYER_GOALS/
    PLAYER_SAVES only, run by scripts/auto_final_pass.py for fixtures
    within roughly 1-2 hours of kickoff that already have an original
    slate. Deliberately does NOT call generate_for_fixture() or share
    its "one slate, ever" guard (SELECT 1 FROM predictions WHERE
    match_id = %s) -- that guard exists to prevent an accidental
    duplicate full slate (real incident, see its own comment), not to
    block this intentional, additive second prediction. Writes under a
    distinct model_version (player_props_lineup_confirmed_v1) so the
    ledger keeps both rows (ADR-002/008, append-only) -- see
    sql/migrations/0036_final_pass_tiebreak.sql for how v_graded_predictions
    picks this one as "official" once it exists.
    """
    now = datetime.now(timezone.utc)
    kickoff_aware = kickoff if kickoff.tzinfo else kickoff.replace(tzinfo=timezone.utc)
    if now >= kickoff_aware:
        if verbose:
            log.info("skip final pass: kickoff already passed",
                     extra={"league": league, "home": home, "away": away})
        return None

    cur.execute(
        """SELECT 1 FROM futbol.predictions p
           JOIN futbol.model_versions mv ON mv.model_version_id = p.model_version_id
           WHERE p.match_id = %s AND mv.model_name = 'player_props_lineup_confirmed_v1'
           LIMIT 1""", (match_id,))
    if cur.fetchone():
        if verbose:
            log.info("skip final pass: already has one",
                     extra={"league": league, "home": home, "away": away})
        return None

    cur.execute("SELECT api_football_fixture_id FROM futbol.matches WHERE match_id = %s", (match_id,))
    row = cur.fetchone()
    fixture_id = row[0] if row else None
    if fixture_id is not None:
        try:
            session = api_football_session()
            fetch_and_store_injuries(session, cur, fixture_id)
            conn.commit()
        except Exception:
            conn.rollback()
            if verbose:
                log.warning("final pass: /injuries poll failed -- proceeding with "
                           "whatever was already fetched (falls back further if none)",
                           extra={"league": league, "home": home, "away": away},
                           exc_info=True)

    candidates = build_player_props_candidates(cur, match_id, kickoff, home_id, away_id)
    candidates = log_degenerate_candidates(cur, match_id, candidates, verbose)
    # size=20 (same as the original slate's build_slate call) even though
    # this candidate pool is small (at most ~6 players) -- build_slate's
    # own in_band[:size-5] slicing goes wrong for size < 5, and every
    # real candidate already passed its own probability-band filter in
    # build_player_goal_inference/build_player_saves_inference, so a
    # generous size here just means "keep everything that qualified."
    slate = build_slate(candidates, band=TARGET_BAND, size=20)

    _mv_params = json.dumps({"note": "close-to-kickoff refresh of PLAYER_GOALS/"
                                     "PLAYER_SAVES using real /injuries + "
                                     "/fixtures/lineups data where available; "
                                     "see docs/DECISIONS.md ADR-010"})
    cur.execute(
        """INSERT INTO futbol.model_versions (model_name, version_tag, params)
           VALUES ('player_props_lineup_confirmed_v1', 'v1', %s)
           ON CONFLICT (model_name, version_tag) DO UPDATE SET params = EXCLUDED.params
           RETURNING model_version_id""",
        (_mv_params,))
    mvid = cur.fetchone()[0]

    n = persist_slate(conn, match_id, mvid, slate)
    if verbose:
        log.info("final pass written", extra={
            "league": league, "home": home, "away": away,
            "n_predictions": n, "match_id": match_id, "model_version_id": mvid,
        })
    return n


def generate_for_fixture(conn, cur, league: str, home: str, away: str,
                         match_id: int, kickoff: datetime, home_id: int, away_id: int,
                         verbose: bool = True) -> int | None:
    now = datetime.now(timezone.utc)
    kickoff_aware = kickoff if kickoff.tzinfo else kickoff.replace(tzinfo=timezone.utc)
    if now >= kickoff_aware:
        if verbose:
            log.info("skip: kickoff already passed",
                     extra={"league": league, "home": home, "away": away})
        return None

    # ADR-012: never lock a slate more than SLATE_WINDOW_DAYS out, whoever
    # the caller is -- injury and suspension news only arrives in the last
    # few days, and a slate locked earlier can never see it.
    if kickoff_aware - now > timedelta(days=SLATE_WINDOW_DAYS):
        if verbose:
            log.info("skip: kickoff outside the slate window",
                     extra={"league": league, "home": home, "away": away,
                            "window_days": SLATE_WINDOW_DAYS})
        return None

    # A fixture gets one slate, ever -- persist_slate's ON CONFLICT dedupes
    # by (match_id, model_version_id, ...), which does NOT catch a re-run
    # under a different model_version_id (e.g. after a retrain), so a
    # manual re-run against an already-slated match would otherwise double
    # the fixture's predictions. auto_slate.py's own query already excludes
    # already-slated matches, but that guard lived only there -- this
    # check belongs here so it protects every caller, not just the cron
    # entry point. (Real incident: match_id 4456 got slated twice, three
    # weeks apart under two different model_version_id rows, producing 14
    # duplicate prediction pairs that are now permanently unfixable since
    # both copies were already graded before this was caught.) A slate
    # that was entirely voided as stale (ADR-012) doesn't count.
    if has_live_slate(cur, match_id):
        if verbose:
            log.info("skip: already has a slate",
                     extra={"league": league, "home": home, "away": away})
        return None

    dc, dc_meta = fit_dixon_coles(cur, league)
    if home not in dc.teams or away not in dc.teams:
        if verbose:
            log.info("skip: team(s) not in fitted list",
                     extra={"league": league, "home": home, "away": away})
        return None
    mk = derive_markets(dc.predict(home, away))

    candidates = [
        Inference("1X2", f"{home} win", None, "home", mk["home_win"], home_id),
        Inference("1X2", "Draw (90 min)", None, "draw", mk["draw"]),
        Inference("1X2", f"{away} win", None, "away", mk["away_win"], away_id),
        Inference("TOTAL_GOALS", "Over 2.5 goals", 2.5, "over", mk["over_2.5"]),
        Inference("BTTS", "Both teams to score", None, "yes", mk["btts_yes"]),
    ]

    # Point-in-time provenance for the Dixon-Coles markets (the props snapshots below cover the other ones).
    dc_snap = build_dc_snapshot(rates=dc.rates(home, away), dc_meta=dc_meta, cutoff=now, kickoff=kickoff_aware)
    for cand in candidates:
        cand.snapshot = dc_snap

    props_meta = {}
    if lgb is not None and any(league in spec["leagues"] for spec in PROPS_MARKETS.values()):
        home_meta: dict = {}
        away_meta: dict = {}
        home_form = current_form(cur, home_id, kickoff, meta_out=home_meta)
        away_form = current_form(cur, away_id, kickoff, meta_out=away_meta)
        if home_form and away_form:
            cur.execute("SELECT referee FROM futbol.matches WHERE match_id = %s", (match_id,))
            row = cur.fetchone()
            referee = row[0] if row else None
            for market, spec in PROPS_MARKETS.items():
                if league not in spec["leagues"]:
                    continue
                model, _, calibrators, meta = fit_props_model(cur, market)
                props_meta[market] = meta
                # CARDS' referee_avg_cards_r10 needs the real assigned
                # referee, which is essentially never known this far
                # ahead of kickoff (see PROPS_MARKETS["CARDS"]'s
                # comment) -- falls back to fit_props_model's league-wide
                # average. Copies rather than mutates home_form/away_form:
                # those dicts are reused for every market in this loop.
                if market == "CARDS":
                    home_market_form = {**home_form, "referee_avg_cards_r10": meta["referee_fallback"]}
                    away_market_form = {**away_form, "referee_avg_cards_r10": meta["referee_fallback"]}
                else:
                    home_market_form, away_market_form = home_form, away_form
                for form, meta_f, is_home, tid, tname in (
                        (home_market_form, home_meta, True, home_id, home),
                        (away_market_form, away_meta, False, away_id, away)):
                    infs = build_props_inferences(model, form, is_home, tid, market, tname, calibrators)
                    snap = build_snapshot(
                        market=market, features=form, feature_cols=spec["features"], is_home=is_home,
                        cutoff=now, kickoff=kickoff_aware, form_meta=meta_f, model_tag=_PROPS_SNAPSHOT_TAG,
                        referee=referee,
                        referee_used="league_average_fallback" if market == "CARDS" else None)
                    for inf in infs:
                        inf.snapshot = snap
                    candidates += infs

        if league in PLAYER_PROPS_LEAGUES:
            try:
                candidates += build_player_props_candidates(
                    cur, match_id, kickoff, home_id, away_id)
            except Exception:
                if verbose:
                    log.warning("player props skipped",
                               extra={"league": league, "home": home, "away": away},
                               exc_info=True)

    candidates = log_degenerate_candidates(cur, match_id, candidates, verbose)
    slate = build_slate(candidates, band=TARGET_BAND, size=20)

    # Stable per league+code-version, NOT per fixture -- every fixture in
    # this league on this code version dedupes into the same row via
    # ON CONFLICT, so the registry actually means something (was
    # previously f"{home}_v_{away}_{date}", which never conflicted and
    # minted one throwaway row per fixture forever).
    _mv_name = f"slate_generator_{league.lower()}"
    _mv_tag = "v4"  # v4: 50/50 goals+xG blend (ADR-016); v3: ridge (ADR-014); v2: 3-day window (ADR-012)
    _mv_window = dc_meta["training_window"]
    _mv_params = json.dumps({"dixon_coles": {"xi": dc_meta["xi"], "reg": dc_meta["reg"],
                                              "xg_blend_weight": dc_meta["xg_blend_weight"]},
                              "props": {m: meta["hyperparams"] | {"features": meta["features"]}
                                        for m, meta in props_meta.items()}})
    _mv_metrics = json.dumps({"dixon_coles_n_matches": dc_meta["n_matches"],
                               "props_oof_mae": {m: meta["oof_mae"] for m, meta in props_meta.items()},
                               "props_n_rows": {m: meta["n_rows"] for m, meta in props_meta.items()}})
    cur.execute(
        """INSERT INTO futbol.model_versions
             (model_name, version_tag, training_window, params, train_metrics)
           VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (model_name, version_tag) DO UPDATE
             SET training_window = EXCLUDED.training_window,
                 params = EXCLUDED.params,
                 train_metrics = EXCLUDED.train_metrics
           RETURNING model_version_id""",
        (_mv_name, _mv_tag, _mv_window, _mv_params, _mv_metrics))
    mvid = cur.fetchone()[0]
    record_model_version_history(cur, _mv_name, _mv_tag, _mv_window, _mv_params, _mv_metrics)

    n = persist_slate(conn, match_id, mvid, slate)
    # Provenance, not the ledger: a failure here must never lose or block the slate itself.
    try:
        n_snap = record_snapshots(conn, match_id, mvid, slate)
    except Exception:
        conn.rollback()
        n_snap = 0
        log.error("prediction snapshots NOT recorded", extra={"match_id": match_id}, exc_info=True)
    if verbose:
        log.info("slate written", extra={
            "league": league, "home": home, "away": away,
            "n_predictions": n, "match_id": match_id, "model_version_id": mvid,
            "n_snapshots": n_snap,
        })
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--league", required=True)
    ap.add_argument("--home", required=True)
    ap.add_argument("--away", required=True)
    args = ap.parse_args()

    # Manual/dev entry point (auto_slate.py's automated path configures
    # its own job-specific logging before calling generate_for_fixture) --
    # still JSON so this stays consistent with everything else, and so a
    # manual run's own generate_for_fixture log lines land in Loki too.
    from ops.json_logging import configure_json_logging
    configure_json_logging(f"generate_slate:{args.league}")

    conn = psycopg2.connect(DSN)
    with conn.cursor() as cur:
        fixture = find_fixture(cur, args.league, args.home, args.away)
        if not fixture:
            print(f"ERROR: no fixture found for {args.home} vs {args.away} in {args.league}")
            return
        match_id, kickoff, status, home_id, away_id = fixture
        print(f"Fixture: {args.home} vs {args.away} ({args.league})")
        print(f"Status: {status}, kickoff: {kickoff}")
        generate_for_fixture(conn, cur, args.league, args.home, args.away,
                             match_id, kickoff, home_id, away_id)
    conn.close()


if __name__ == "__main__":
    main()
