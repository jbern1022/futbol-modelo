"""
Shadow (challenger) predictions (Todoist 6hqqP99w59C6F7vf, ADR-021, migration 0047).

Runs against a THROWAWAY Postgres (FUTBOL_TEST_DSN, schema.sql already applied); skipped otherwise.
Governance events and shadow rows are committed and immutable, so every test uses its own league code.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from evaluation.governance_store import record_event
from evaluation.promotion import head_to_head
from evaluation.shadow import (
    challenger_rows, champion_rows, grade_shadow_predictions, graded_shadow_count, record_shadow_prediction,
)

DSN = os.environ.get("FUTBOL_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="FUTBOL_TEST_DSN not set (throwaway database)")

MARKET = "TOTAL_GOALS"
FUTURE = datetime.now(timezone.utc) + timedelta(days=30)


@pytest.fixture
def db():
    conn = psycopg2.connect(DSN)
    code = f"S{uuid.uuid4().hex[:8]}"
    with conn.cursor() as cur:
        cur.execute("INSERT INTO futbol.leagues (code, name) VALUES (%s,%s) RETURNING league_id", (code, code))
        lid = cur.fetchone()[0]
        cur.execute("INSERT INTO futbol.seasons (league_id, label) VALUES (%s,'2026-27') RETURNING season_id", (lid,))
        sid = cur.fetchone()[0]
        teams = []
        for n in ("a", "b"):
            cur.execute("INSERT INTO futbol.teams (name) VALUES (%s) RETURNING team_id", (f"{code}{n}",))
            teams.append(cur.fetchone()[0])
        mvs = []
        for tag in ("champ", "chall"):
            cur.execute("INSERT INTO futbol.model_versions (model_name, version_tag) VALUES (%s,%s) "
                        "RETURNING model_version_id", (f"shadow_{code}", tag))
            mvs.append(cur.fetchone()[0])
    conn.commit()
    ctx = {"conn": conn, "league": code, "season": sid, "teams": teams, "champ": mvs[0], "chall": mvs[1]}
    yield ctx
    conn.rollback()
    conn.close()


def _match(ctx, kickoff=FUTURE, offset=0):
    with ctx["conn"].cursor() as cur:
        cur.execute("""INSERT INTO futbol.matches (season_id, home_team_id, away_team_id, kickoff_utc, status)
                       VALUES (%s,%s,%s,%s,'scheduled') RETURNING match_id""",
                    (ctx["season"], ctx["teams"][0], ctx["teams"][1], kickoff + timedelta(hours=offset)))
        mid = cur.fetchone()[0]
    ctx["conn"].commit()
    return mid


def _register(ctx):
    record_event(ctx["conn"], ctx["league"], MARKET, "CHAMPION_ASSIGNED", model_version_id=ctx["champ"],
                 approved_by="joe")
    record_event(ctx["conn"], ctx["league"], MARKET, "CHALLENGER_REGISTERED", model_version_id=ctx["chall"])


def _shadow(ctx, mid, p=0.6, **kw):
    return record_shadow_prediction(ctx["conn"], match_id=mid, model_version_id=ctx["chall"], market=MARKET,
                                    probability=p, side="over", line=2.5, **kw)


def _finish(ctx, mid, home, away):
    with ctx["conn"].cursor() as cur:
        cur.execute("UPDATE futbol.matches SET status='final', home_score=%s, away_score=%s, "
                    "kickoff_utc = now() - interval '1 day' WHERE match_id=%s", (home, away, mid))
    ctx["conn"].commit()


def test_unregistered_model_cannot_write_a_shadow_row(db):
    mid = _match(db)
    with pytest.raises(psycopg2.Error, match="not a registered challenger"):
        _shadow(db, mid)
    db["conn"].rollback()


def test_registered_challenger_can_write_until_it_is_retired(db):
    _register(db)
    assert _shadow(db, _match(db)) > 0
    record_event(db["conn"], db["league"], MARKET, "CHALLENGER_RETIRED", model_version_id=db["chall"])
    with pytest.raises(psycopg2.Error, match="not a registered challenger"):
        _shadow(db, _match(db, offset=1))
    db["conn"].rollback()


def test_challenger_for_another_market_or_league_is_refused(db):
    record_event(db["conn"], db["league"], "CORNERS", "CHALLENGER_REGISTERED", model_version_id=db["chall"])
    with pytest.raises(psycopg2.Error, match="not a registered challenger"):
        _shadow(db, _match(db))  # registered for CORNERS, writing TOTAL_GOALS
    db["conn"].rollback()


def test_shadow_row_locked_at_or_after_kickoff_is_refused(db):
    _register(db)
    mid = _match(db, kickoff=datetime.now(timezone.utc) + timedelta(hours=1))
    with db["conn"].cursor() as cur, pytest.raises(psycopg2.Error, match="locked after kickoff"):
        cur.execute("""INSERT INTO futbol.shadow_predictions (match_id, model_version_id, market, side, line,
                           probability, locked_at) VALUES (%s,%s,%s,'over',2.5,0.6, now() + interval '2 hours')""",
                    (mid, db["chall"], MARKET))
    db["conn"].rollback()


def test_shadow_rows_and_grades_are_immutable(db):
    _register(db)
    mid = _match(db)
    sid = _shadow(db, mid)
    _finish(db, mid, 2, 1)
    grade_shadow_predictions(db["conn"], lambda *a: {}, set())
    for sql in ("UPDATE futbol.shadow_predictions SET probability = 0.9 WHERE shadow_prediction_id = %s",
                "DELETE FROM futbol.shadow_predictions WHERE shadow_prediction_id = %s",
                "UPDATE futbol.shadow_prediction_grades SET outcome = 'miss' WHERE shadow_prediction_id = %s",
                "DELETE FROM futbol.shadow_prediction_grades WHERE shadow_prediction_id = %s"):
        with db["conn"].cursor() as cur, pytest.raises(psycopg2.Error, match="immutable"):
            cur.execute(sql, (sid,))
        db["conn"].rollback()


def test_shadow_predictions_never_reach_the_public_ledger_views(db):
    _register(db)
    mid = _match(db)
    _shadow(db, mid)
    _finish(db, mid, 3, 0)
    grade_shadow_predictions(db["conn"], lambda *a: {}, set())
    with db["conn"].cursor() as cur:
        cur.execute("SELECT count(*) FROM futbol.v_graded_predictions WHERE match_id = %s", (mid,))
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT count(*) FROM futbol.predictions WHERE match_id = %s", (mid,))
        assert cur.fetchone()[0] == 0


def test_shadow_grading_uses_the_ledger_rules_and_waits_for_missing_stats(db):
    _register(db)
    over, under = _match(db), _match(db, offset=1)
    _shadow(db, over)
    _shadow(db, under, p=0.4)
    _finish(db, over, 2, 1)    # 3 goals: over 2.5 hits
    _finish(db, under, 1, 0)   # 1 goal: over 2.5 misses
    res = grade_shadow_predictions(db["conn"], lambda *a: {}, set())
    assert res == {"graded": 2, "void": 0, "skipped_no_stats": 0}
    with db["conn"].cursor() as cur:
        cur.execute("""SELECT p.match_id, g.outcome FROM futbol.shadow_prediction_grades g
                       JOIN futbol.shadow_predictions p USING (shadow_prediction_id)
                       WHERE p.match_id IN (%s,%s)""", (over, under))
        assert dict(cur.fetchall()) == {over: "hit", under: "miss"}
    # a second run grades nothing new
    assert grade_shadow_predictions(db["conn"], lambda *a: {}, set())["graded"] == 0


def test_market_whose_stats_are_missing_is_skipped_not_guessed(db):
    record_event(db["conn"], db["league"], "CORNERS", "CHALLENGER_REGISTERED", model_version_id=db["chall"])
    mid = _match(db)
    record_shadow_prediction(db["conn"], match_id=mid, model_version_id=db["chall"], market="CORNERS",
                             probability=0.6, side="over", line=4.5, subject_team_id=db["teams"][0])
    _finish(db, mid, 1, 1)
    res = grade_shadow_predictions(db["conn"], lambda *a: {}, {"CORNERS"})
    assert res["skipped_no_stats"] == 1 and res["graded"] == 0


def test_matched_head_to_head_from_ledger_and_shadow_rows(db):
    _register(db)
    conn = db["conn"]
    for i, (home, away) in enumerate([(2, 1), (0, 0), (3, 2), (1, 0)]):
        mid = _match(db, offset=i)
        _shadow(db, mid, p=0.7)
        with conn.cursor() as cur:   # champion ledger row for the same prediction
            cur.execute("""INSERT INTO futbol.predictions (match_id, model_version_id, market, statement, line, side,
                               probability) VALUES (%s,%s,%s,'x',2.5,'over',0.55)""", (mid, db["champ"], MARKET))
            cur.execute("SELECT currval('futbol.predictions_prediction_id_seq')")
            pid = cur.fetchone()[0]
        conn.commit()
        _finish(db, mid, home, away)
        with conn.cursor() as cur:
            cur.execute("INSERT INTO futbol.prediction_grades (prediction_id, outcome, grader_version) "
                        "VALUES (%s, %s, 'test')", (pid, "hit" if home + away > 2.5 else "miss"))
        conn.commit()
    grade_shadow_predictions(conn, lambda *a: {}, set())
    assert graded_shadow_count(conn, db["league"], MARKET, db["chall"]) == 4
    champ = champion_rows(conn, db["league"], MARKET, db["champ"])
    chall = challenger_rows(conn, db["league"], MARKET, db["chall"])
    h = head_to_head(champ, chall, n_boot=200)
    assert h["n_matched"] == 4 and h["n_champion_only"] == 0 and h["n_challenger_only"] == 0
    assert h["auto_promote"] is False and h["winner_selected"] is False
