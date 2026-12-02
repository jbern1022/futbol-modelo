"""scripts/refresh_team_fixtures.py: incremental refresh of futbol.team_fixtures (Todoist 6hf57M7W6CgXjH77).

No network and no database: a fake API callable and a fake cursor stand in for both."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from refresh_team_fixtures import current_labels, refresh  # noqa: E402


def _fx(fid, home_id, away_id, status="FT", league="Premier League"):
    return {"fixture": {"id": fid, "date": "2026-11-20T15:00:00+00:00", "status": {"short": status}},
            "league": {"id": 39, "name": league},
            "teams": {"home": {"id": home_id, "name": "H"}, "away": {"id": away_id, "name": "A"}}}


class FakeCursor:
    def __init__(self):
        self.batches = []

    def executemany(self, sql, rows):
        assert "ON CONFLICT (team_id, api_fixture_id) DO UPDATE" in sql
        self.batches.append(list(rows))


def test_current_labels_picks_highest_label_per_league():
    rows = [("EPL", "2025-26"), ("EPL", "2026-27"), ("EPL", "2021-22"), ("MLS", "2025"), ("MLS", "2026")]
    assert current_labels(rows) == {"EPL": "2026-27", "MLS": "2026"}


def test_refresh_upserts_every_team_and_uses_the_season_start_year():
    calls = []

    def fetch(params):
        calls.append(params)
        return [_fx(1, 42, 9, status="FT"), _fx(2, 9, 42, status="NS")]

    cur = FakeCursor()
    summary = refresh(cur, [(7, 42, "EPL", "2026-27")], fetch)
    assert calls == [{"team": 42, "season": 2026}]
    assert summary == {"teams": 1, "rows": 2, "failed": []}
    # status of an already-stored fixture must be carried through so NS rows get updated to FT
    assert [r[6] for r in cur.batches[0]] == ["FT", "NS"]


def test_one_team_failing_does_not_stop_the_others_and_is_reported():
    def fetch(params):
        if params["team"] == 42:
            raise RuntimeError("API-Football request to fixtures failed after 3 attempts")
        return [_fx(5, 77, 9)]

    cur = FakeCursor()
    summary = refresh(cur, [(7, 42, "EPL", "2026-27"), (8, 77, "EPL", "2026-27")], fetch)
    assert summary["teams"] == 2
    assert summary["rows"] == 1
    assert summary["failed"] == [(7, "EPL", "RuntimeError")]
    assert len(cur.batches) == 1  # nothing written for the failed team


def test_friendlies_are_not_written():
    cur = FakeCursor()
    refresh(cur, [(7, 42, "EPL", "2026-27")], lambda p: [_fx(1, 42, 9, league="Friendlies Clubs")])
    assert cur.batches == [[]] or cur.batches == []


def test_dry_run_calls_the_api_but_never_writes():
    cur = FakeCursor()
    summary = refresh(cur, [(7, 42, "EPL", "2026-27")], lambda p: [_fx(1, 42, 9)], dry_run=True)
    assert summary["rows"] == 1
    assert cur.batches == []


def test_exit_code_is_nonzero_only_when_a_team_failed():
    from refresh_team_fixtures import exit_code
    assert exit_code({"teams": 3, "rows": 9, "failed": []}) == 0
    assert exit_code({"teams": 3, "rows": 6, "failed": [(1, "EPL", "RuntimeError")]}) == 1


def test_no_teams_at_all_is_a_failure_not_a_silent_success():
    from refresh_team_fixtures import exit_code
    with pytest.raises(RuntimeError):
        exit_code({"teams": 0, "rows": 0, "failed": []})
