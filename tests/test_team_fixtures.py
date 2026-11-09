"""backfill_team_fixtures.py parsing: friendlies are dropped, home/away is
taken from the team's own API id."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from backfill_team_fixtures import rows_for_team  # noqa: E402


def _fx(fid, league, home_id, away_id):
    return {"fixture": {"id": fid, "date": "2025-01-01T15:00:00+00:00", "status": {"short": "FT"}},
            "league": {"id": 1, "name": league},
            "teams": {"home": {"id": home_id}, "away": {"id": away_id}}}


def test_friendlies_are_dropped_and_home_is_detected():
    rows = rows_for_team(7, 42, [_fx(1, "Premier League", 42, 9), _fx(2, "Friendlies Clubs", 42, 9),
                                 _fx(3, "UEFA Champions League", 9, 42)])
    assert [(r[1], r[3], r[5]) for r in rows] == [(1, "Premier League", True), (3, "UEFA Champions League", False)]


def _fx2(fid, league, home, away, venue=None):
    fx = {"fixture": {"id": fid, "date": "2025-01-01T15:00:00+00:00", "status": {"short": "FT"}},
          "league": {"id": 1, "name": league}, "teams": {"home": home, "away": away}}
    if venue is not None:
        fx["fixture"]["venue"] = venue
    return fx


def test_opponent_and_venue_are_recorded_from_the_teams_own_point_of_view():
    home = {"id": 42, "name": "Arsenal"}
    away = {"id": 9, "name": "Bayern Munich"}
    venue = {"id": 494, "name": "Emirates Stadium", "city": "London"}
    as_home = rows_for_team(7, 42, [_fx2(1, "UEFA Champions League", home, away, venue)])[0]
    as_away = rows_for_team(8, 9, [_fx2(1, "UEFA Champions League", home, away, venue)])[0]
    assert as_home[5] is True and as_home[7:] == (9, "Bayern Munich", 494, "Emirates Stadium", "London")
    assert as_away[5] is False and as_away[7:] == (42, "Arsenal", 494, "Emirates Stadium", "London")


def test_missing_venue_is_none_not_guessed_and_original_positions_are_unchanged():
    row = rows_for_team(7, 42, [_fx2(5, "FA Cup", {"id": 42, "name": "A"}, {"id": 9, "name": "B"})])[0]
    assert row[:7] == (7, 5, "2025-01-01T15:00:00+00:00", "FA Cup", 1, True, "FT")
    assert row[9:] == (None, None, None)
    partial = rows_for_team(7, 42, [_fx2(6, "FA Cup", {"id": 42, "name": "A"}, {"id": 9, "name": "B"},
                                         {"id": None, "name": "Wembley", "city": None})])[0]
    assert partial[9:] == (None, "Wembley", None)
