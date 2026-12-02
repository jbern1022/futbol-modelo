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
