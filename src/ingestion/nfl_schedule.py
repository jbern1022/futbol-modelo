"""
NFL schedule source, replacing nfl_data_py.import_schedules.

nfl_data_py==0.3.3 reads http://www.habitatring.com/games.csv, which began returning a final 404 in late
November 2026 (found 2026-12-02: every futbol-nightly-refresh since ~2026-11-28 failed its two NFL steps with
HTTP 404). The same dataset is maintained in the nflverse/nfldata repository, so we read that directly. Verified
2026-12-02: same columns we use (game_id, season, week, home_team, away_team, gameday, gametime, home_score,
away_score, overtime), 32 teams with the abbreviations our teams table already uses (LA for the Rams), 272
games for the 2026 season.

Kept free of the nfl_data_py import so CI (which does not install it) can test this.
"""
from __future__ import annotations

import pandas as pd

SCHEDULE_URL = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"


def import_schedules(years: list[int] | range) -> pd.DataFrame:
    """Same contract as nfl_data_py.import_schedules (list/range of seasons, nothing before 1999), except that
    an empty result raises: the old behaviour would have the caller upsert zero games and report success."""
    if not isinstance(years, (list, range)):
        raise ValueError("Input must be list or range.")
    if min(years) < 1999:
        raise ValueError("Data not available before 1999.")
    df = pd.read_csv(SCHEDULE_URL)
    df = df[df["season"].isin(years)]
    if df.empty:
        raise RuntimeError(f"nflverse schedule has no games for seasons {list(years)}")
    return df
