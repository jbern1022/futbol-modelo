"""src/ingestion/nfl_schedule.py replaces nfl_data_py.import_schedules, which hard-codes
http://www.habitatring.com/games.csv (404 since late Nov 2026; the nightly refresh's NFL steps failed
every night). Same CSV, now read from the nflverse/nfldata repo. No network: read_csv is faked."""
import pandas as pd
import pytest

from ingestion import nfl_schedule


def _frame():
    return pd.DataFrame({"game_id": ["2025_01_A_B", "2026_01_A_B", "2026_02_A_B"], "season": [2025, 2026, 2026],
                         "week": [1, 1, 2], "home_team": ["A", "A", "B"], "away_team": ["B", "B", "A"]})


def test_filters_to_the_requested_seasons_and_reads_the_nflverse_url(monkeypatch):
    seen = []
    monkeypatch.setattr(nfl_schedule.pd, "read_csv", lambda url: (seen.append(url), _frame())[1])
    df = nfl_schedule.import_schedules([2026])
    assert list(df["game_id"]) == ["2026_01_A_B", "2026_02_A_B"]
    assert seen == [nfl_schedule.SCHEDULE_URL]
    assert "habitatring" not in nfl_schedule.SCHEDULE_URL
    assert nfl_schedule.SCHEDULE_URL.startswith("https://")


def test_an_empty_result_raises_instead_of_silently_writing_nothing(monkeypatch):
    monkeypatch.setattr(nfl_schedule.pd, "read_csv", lambda url: _frame())
    with pytest.raises(RuntimeError, match="no games"):
        nfl_schedule.import_schedules([2031])


def test_same_input_rules_as_the_library():
    with pytest.raises(ValueError):
        nfl_schedule.import_schedules(2026)          # must be a list/range
    with pytest.raises(ValueError):
        nfl_schedule.import_schedules([1998])        # data starts 1999


# ---- weekly rosters: nfl_data_py.import_weekly_rosters ALSO reads the dead habitatring.com schedule ------------

def _roster():
    return pd.DataFrame({
        "season": [2026, 2026, 2026], "week": [1, 1, 2], "team": ["A", "B", "A"],
        "gsis_id": ["00-1", "00-2", "00-1"], "full_name": ["P One", "P Two", "P One"],
        "birth_date": ["2000-01-01", "1995-06-15", "2000-01-01"],
        "status": ["ACT", "RES", "ACT"], "status_description_abbr": ["A01", "R01", "A01"]})


def _sched():
    return pd.DataFrame({"game_id": ["g1", "g2"], "season": [2026, 2026], "week": [1, 2],
                         "gameday": ["2026-09-13", "2026-09-20"], "home_team": ["A", "B"],
                         "away_team": ["B", "A"]})


def _fake(monkeypatch):
    monkeypatch.setattr(nfl_schedule.pd, "read_parquet", lambda url: _roster())
    monkeypatch.setattr(nfl_schedule.pd, "read_csv", lambda url: _sched())


def test_weekly_rosters_renames_ids_and_parses_birth_dates_like_the_library(monkeypatch):
    _fake(monkeypatch)
    r = nfl_schedule.import_weekly_rosters([2026])
    assert {"player_id", "player_name"} <= set(r.columns) and "gsis_id" not in r.columns
    assert str(r["birth_date"].dtype).startswith("datetime64")
    assert list(r["status"]) == ["ACT", "RES", "ACT"]


def test_weekly_rosters_age_is_measured_at_the_teams_game_that_week(monkeypatch):
    _fake(monkeypatch)
    r = nfl_schedule.import_weekly_rosters([2026])
    # P One (born 2000-01-01), team A, week 1: A is at home on 2026-09-13 -> 26.7 years
    age = r.loc[(r.player_id == "00-1") & (r.week == 1), "age"].iloc[0]
    assert age == pytest.approx(round((pd.Timestamp("2026-09-13") - pd.Timestamp("2000-01-01")).days / 365.25, 3))
    # P One, week 2: A is away on 2026-09-20
    assert r.loc[(r.player_id == "00-1") & (r.week == 2), "age"].iloc[0] > age


def test_weekly_rosters_reads_the_nflverse_release_not_habitatring(monkeypatch):
    seen = []
    monkeypatch.setattr(nfl_schedule.pd, "read_parquet", lambda url: (seen.append(url), _roster())[1])
    monkeypatch.setattr(nfl_schedule.pd, "read_csv", lambda url: (seen.append(url), _sched())[1])
    nfl_schedule.import_weekly_rosters([2026])
    assert seen[0] == nfl_schedule.WEEKLY_ROSTER_URL.format(2026)
    assert all("habitatring" not in u for u in seen)


def test_no_code_calls_the_library_functions_that_read_the_dead_url():
    """nfl_data_py's import_schedules and import_weekly_rosters both read http://www.habitatring.com/games.csv
    (404). Use ingestion.nfl_schedule's versions. A grep test, because the first fix missed a second caller."""
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parent.parent
    bad = re.compile(r"\bnfl\.import_(schedules|weekly_rosters)\(")
    offenders = [str(p.relative_to(root)) for d in ("src", "scripts", "api") for p in (root / d).rglob("*.py")
                 if bad.search(p.read_text()) and p.name != "nfl_schedule.py"]
    assert offenders == []
