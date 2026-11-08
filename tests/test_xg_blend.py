"""
Goals + xG blend (ADR-016). Ratings fit to xG are blended 50/50 with the
goals fit on the log-rate scale; promoted after the pre-registered La
Liga test (scripts/experiment_xg_blend.py --fixed-w 0.5: pooled RPS
-0.0026, 95% CI [-0.0037, -0.0014] over 1,514 matches).
"""
import numpy as np
import pandas as pd
import pytest

from dixon_coles import DixonColes, derive_markets
from models.xg_blend import BlendedDixonColes, XgRatings


def _league(seed=3, n_teams=8, rounds=4):
    rng = np.random.default_rng(seed)
    teams = [f"T{i}" for i in range(n_teams)]
    rows, day = [], pd.Timestamp("2025-08-01")
    for _ in range(rounds):
        for i, h in enumerate(teams):
            for a in teams[i + 1:]:
                hx, ax = rng.gamma(4, 0.38), rng.gamma(4, 0.30)
                rows.append({"date": day, "home": h, "away": a, "hg": int(rng.poisson(hx)),
                             "ag": int(rng.poisson(ax)), "hxg": hx, "axg": ax})
                day += pd.Timedelta(days=1)
    return pd.DataFrame(rows)


def test_rates_are_the_log_scale_blend_of_both_fits():
    df = _league()
    goals = DixonColes(xi=0.0015).fit(df[["date", "home", "away", "hg", "ag"]], reg=0.25)
    xg = XgRatings().fit(df, xi=0.0015, reg=0.25)
    blended = BlendedDixonColes(goals, xg, weight=0.5)
    lam_g, mu_g, rho = goals.rates("T1", "T2")
    llam_x, lmu_x = xg.log_rates("T1", "T2")
    lam, mu, rho_b = blended.rates("T1", "T2")
    assert lam == pytest.approx(np.exp(0.5 * np.log(lam_g) + 0.5 * llam_x))
    assert mu == pytest.approx(np.exp(0.5 * np.log(mu_g) + 0.5 * lmu_x))
    assert rho_b == rho


def test_predict_is_a_proper_distribution_and_teams_match_the_goals_fit():
    df = _league()
    blended = BlendedDixonColes.fit(df, xi=0.0015, reg=0.25, weight=0.5)
    mk = derive_markets(blended.predict("T0", "T5"))
    assert mk["home_win"] + mk["draw"] + mk["away_win"] == pytest.approx(1.0)
    assert set(blended.teams) == set(df.home) | set(df.away)


def test_team_without_xg_falls_back_to_goals_rates():
    df = _league()
    df.loc[(df.home == "T7") | (df.away == "T7"), ["hxg", "axg"]] = np.nan
    blended = BlendedDixonColes.fit(df, xi=0.0015, reg=0.25, weight=0.5)
    assert blended.rates("T7", "T1") == pytest.approx(blended.goals.rates("T7", "T1"))


# ---- Round 6 acceptance tests (2026-11-05 audit, #4): missing historical xG -----------------------------
# Rules under test: a league without xG, or a window without it, uses the separately named goals-only model;
# missing xG is never imputed (zero, goals or an estimate); partial coverage is reported, not hidden; the
# model id and blend weight are always on record; the choice uses only the fit window (no leakage).
from models.xg_blend import GOALS_ONLY_MODEL, XG_BLEND_MODEL, rating_model_choice  # noqa: E402


def test_league_outside_the_blend_set_is_goals_only_even_with_xg_present():
    df = _league()
    c = rating_model_choice("MLS", df.hxg, df.axg)
    assert c["model"] == GOALS_ONLY_MODEL and c["xg_blend_weight"] == 0.0 and "not in XG_BLEND_LEAGUES" in c["reason"]


def test_blend_league_with_xg_is_the_blend_and_records_coverage():
    df = _league()
    c = rating_model_choice("EPL", df.hxg, df.axg)
    assert c["model"] == XG_BLEND_MODEL and c["xg_blend_weight"] == 0.5
    assert c["n_matches"] == c["n_with_xg"] == len(df)


def test_blend_league_whose_window_has_no_xg_falls_back_to_goals_only_with_a_reason():
    df = _league()
    df[["hxg", "axg"]] = np.nan
    c = rating_model_choice("LA_LIGA", df.hxg, df.axg)
    assert c["model"] == GOALS_ONLY_MODEL and c["n_with_xg"] == 0 and "no match" in c["reason"]


def test_xg_on_only_one_team_does_not_count_as_coverage():
    df = _league()
    df["axg"] = np.nan   # home xG present everywhere, away nowhere: nothing usable
    c = rating_model_choice("EPL", df.hxg, df.axg)
    assert c["model"] == GOALS_ONLY_MODEL and c["n_with_xg"] == 0


def test_partial_coverage_is_a_blend_and_reports_how_partial():
    df = _league()
    df.loc[: len(df) // 2, ["hxg", "axg"]] = np.nan   # an early period without xG, later periods with it
    c = rating_model_choice("EPL", df.hxg, df.axg)
    assert c["model"] == XG_BLEND_MODEL
    assert 0 < c["n_with_xg"] < c["n_matches"] == len(df)


def test_missing_xg_is_never_imputed_by_the_xg_fit():
    """The xG ratings are fit only on rows with xG on both teams: filling the gap with goals or zero would
    change the fit, dropping it must not."""
    df = _league()
    gap = df.copy()
    gap.loc[: len(df) // 3, ["hxg", "axg"]] = np.nan
    only_xg_rows = gap.dropna(subset=["hxg", "axg"])
    a = XgRatings().fit(gap, xi=0.0015, reg=0.25)
    b = XgRatings().fit(only_xg_rows, xi=0.0015, reg=0.25)
    assert a.params == pytest.approx(b.params)
    zeroed = gap.fillna({"hxg": 0.0, "axg": 0.0})
    assert not np.allclose(XgRatings().fit(zeroed, xi=0.0015, reg=0.25).params, a.params)


def test_goals_only_and_blend_are_different_models_on_the_same_window():
    df = _league()
    goals_only = DixonColes(xi=0.0015).fit(df[["date", "home", "away", "hg", "ag"]], reg=0.25)
    blended = BlendedDixonColes.fit(df, xi=0.0015, reg=0.25)
    assert goals_only.rates("T1", "T2") != blended.rates("T1", "T2")
    assert GOALS_ONLY_MODEL != XG_BLEND_MODEL


def test_the_choice_depends_only_on_the_supplied_window_so_later_xg_cannot_leak_in():
    df = _league().sort_values("date")
    early = df.iloc[: len(df) // 2].copy()
    early[["hxg", "axg"]] = np.nan                       # the window as it was before xG existed
    later = df.copy()
    assert rating_model_choice("EPL", early.hxg, early.axg)["model"] == GOALS_ONLY_MODEL
    assert rating_model_choice("EPL", later.hxg, later.axg)["model"] == XG_BLEND_MODEL
