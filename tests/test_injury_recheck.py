"""NFL injury re-check (Todoist 6hhrVmC7HwQGQvj7, ADR-022 "not done" list): void already-slated player props for
players who have since been listed Out/Doubtful for the game's week.

Pure planning tests need nothing. The DB tests run against a THROWAWAY Postgres (FUTBOL_TEST_DSN, schema.sql
applied) and are skipped otherwise."""
import os
import uuid
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

from predictions.injury_recheck import GRADER_VERSION, plan_injury_voids, recheck

AS_OF = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
REPORT = [
    {"gsis_id": "00-1", "week": 5, "report_status": "Out", "report_primary_injury": "Knee"},
    {"gsis_id": "00-2", "week": 5, "report_status": "Doubtful", "report_primary_injury": "Ankle"},
    {"gsis_id": "00-3", "week": 5, "report_status": "Questionable", "report_primary_injury": "Hamstring"},
    {"gsis_id": "00-4", "week": 5, "report_status": None, "report_primary_injury": "Back"},        # practice only
    {"gsis_id": "00-5", "week": 4, "report_status": "Out", "report_primary_injury": "Knee"},       # other week
]


def _p(pid, gsis, ref="nflverse:2026_05_TB_CAR"):
    return {"prediction_id": pid, "external_ref": ref, "nfl_player_id": gsis}


def test_out_and_doubtful_are_voided_questionable_and_missing_status_are_not():
    plan = plan_injury_voids([_p(1, "00-1"), _p(2, "00-2"), _p(3, "00-3"), _p(4, "00-4"), _p(5, "00-9")],
                             REPORT, AS_OF)
    assert [pid for pid, _ in plan] == [1, 2]


def test_status_for_a_different_week_does_not_void_this_weeks_game():
    assert plan_injury_voids([_p(1, "00-5")], REPORT, AS_OF) == []
    assert [p for p, _ in plan_injury_voids([_p(1, "00-5", ref="nflverse:2026_04_TB_CAR")], REPORT, AS_OF)] == [1]


def test_keep_policy_voids_only_out():
    plan = plan_injury_voids([_p(1, "00-1"), _p(2, "00-2")], REPORT, AS_OF, doubtful_policy="keep")
    assert [pid for pid, _ in plan] == [1]


def test_reason_names_the_status_the_week_and_the_as_of_time():
    (_, reason), = plan_injury_voids([_p(1, "00-1")], REPORT, AS_OF)
    assert "Out (Knee)" in reason and "week 5" in reason and "2026-12-04 12:00Z" in reason


def test_rows_without_a_player_or_a_parsable_game_id_are_left_alone():
    plan = plan_injury_voids([_p(1, None), _p(2, "00-1", ref=None), _p(3, "00-1", ref="nflverse:garbage")],
                             REPORT, AS_OF)
    assert plan == []


# ---- the real path, against a throwaway database ---------------------------------------------------------------

DSN = os.environ.get("FUTBOL_TEST_DSN")
needs_db = pytest.mark.skipif(not DSN, reason="FUTBOL_TEST_DSN not set (throwaway database)")


@pytest.fixture
def db():
    conn = psycopg2.connect(DSN)
    code = f"N{uuid.uuid4().hex[:8]}"
    with conn.cursor() as cur:
        cur.execute("INSERT INTO futbol.leagues (code, name) VALUES (%s,%s) RETURNING league_id", (code, code))
        lid = cur.fetchone()[0]
        cur.execute("INSERT INTO futbol.seasons (league_id, label) VALUES (%s,'2026') RETURNING season_id", (lid,))
        sid = cur.fetchone()[0]
        teams = []
        for n in ("a", "b"):
            cur.execute("INSERT INTO futbol.teams (name) VALUES (%s) RETURNING team_id", (f"{code}{n}",))
            teams.append(cur.fetchone()[0])
        cur.execute("INSERT INTO futbol.model_versions (model_name, version_tag) VALUES (%s,'v1') "
                    "RETURNING model_version_id", (f"nfl_{code}",))
        mv = cur.fetchone()[0]
        players = {}
        for gsis in ("00-1", "00-2", "00-3"):
            cur.execute("INSERT INTO futbol.players (full_name, nfl_player_id) VALUES (%s,%s) RETURNING player_id",
                        (f"{code}-{gsis}", f"{code}{gsis}"))
            players[gsis] = cur.fetchone()[0]
    conn.commit()
    yield {"conn": conn, "league": code, "season": sid, "teams": teams, "mv": mv, "players": players, "code": code}
    conn.rollback()
    conn.close()


def _match(db, hours_ahead, ref=None, status="scheduled"):
    ref = ref or f"nflverse:2026_05_{uuid.uuid4().hex[:8]}_CAR"   # external_ref is unique across the table
    with db["conn"].cursor() as cur:
        cur.execute("""INSERT INTO futbol.matches (season_id, home_team_id, away_team_id, kickoff_utc, status,
                           external_ref) VALUES (%s,%s,%s,%s,%s,%s) RETURNING match_id""",
                    (db["season"], db["teams"][0], db["teams"][1],
                     datetime.now(timezone.utc) + timedelta(hours=hours_ahead), status, ref))
        mid = cur.fetchone()[0]
    db["conn"].commit()
    return mid


def _pred(db, mid, gsis):
    with db["conn"].cursor() as cur:
        cur.execute("""INSERT INTO futbol.predictions (match_id, model_version_id, market, statement, line, side,
                           probability, subject_player_id)
                       VALUES (%s,%s,'PLAYER_RECEIVING_YARDS','x',50.5,'over',0.55,%s) RETURNING prediction_id""",
                    (mid, db["mv"], db["players"][gsis]))
        pid = cur.fetchone()[0]
    db["conn"].commit()
    return pid


def _report(db):
    return [{"gsis_id": f"{db['code']}00-1", "week": 5, "report_status": "Out", "report_primary_injury": "Knee"},
            {"gsis_id": f"{db['code']}00-2", "week": 5, "report_status": "Questionable", "report_primary_injury": "x"}]


def _grades(db, mid):
    with db["conn"].cursor() as cur:
        cur.execute("""SELECT p.prediction_id, g.outcome, g.grader_version, g.void_reason FROM futbol.predictions p
                       JOIN futbol.prediction_grades g USING (prediction_id) WHERE p.match_id = %s""", (mid,))
        return {r[0]: r[1:] for r in cur.fetchall()}


@needs_db
def test_dry_run_reports_but_writes_nothing(db):
    mid = _match(db, 20)
    out, ok = _pred(db, mid, "00-1"), _pred(db, mid, "00-2")
    result = recheck(db["conn"], _report(db), AS_OF, league=db["league"], apply=False)
    assert [p for p, _ in result["voids"]] == [out] and result["applied"] == 0
    assert _grades(db, mid) == {}
    assert ok  # untouched


@needs_db
def test_apply_voids_the_injured_player_only_with_an_append_only_graded_row(db):
    mid = _match(db, 20)
    out, ok = _pred(db, mid, "00-1"), _pred(db, mid, "00-2")
    result = recheck(db["conn"], _report(db), AS_OF, league=db["league"], apply=True)
    assert result["applied"] == 1
    g = _grades(db, mid)
    assert list(g) == [out]
    assert g[out][0] == "void" and g[out][1] == GRADER_VERSION and "Out (Knee)" in g[out][2]
    assert ok not in g


@needs_db
def test_rerun_is_idempotent(db):
    mid = _match(db, 20)
    _pred(db, mid, "00-1")
    assert recheck(db["conn"], _report(db), AS_OF, league=db["league"], apply=True)["applied"] == 1
    assert recheck(db["conn"], _report(db), AS_OF, league=db["league"], apply=True)["applied"] == 0


@needs_db
def test_games_outside_the_window_or_already_kicked_off_or_final_are_ignored(db):
    far, past, final = _match(db, 500), _match(db, 20), _match(db, 20, status="final")
    for m in (far, past, final):
        _pred(db, m, "00-1")    # a trigger forbids slating after kickoff, so move the kickoff afterwards
    with db["conn"].cursor() as cur:
        cur.execute("UPDATE futbol.matches SET kickoff_utc = now() - interval '3 hours' WHERE match_id = %s", (past,))
    db["conn"].commit()
    result = recheck(db["conn"], _report(db), AS_OF, league=db["league"], apply=True, hours_ahead=96)
    assert result["voids"] == [] and result["applied"] == 0


@needs_db
def test_an_already_graded_prediction_is_never_touched(db):
    mid = _match(db, 20)
    pid = _pred(db, mid, "00-1")
    with db["conn"].cursor() as cur:
        cur.execute("INSERT INTO futbol.prediction_grades (prediction_id, outcome, grader_version) "
                    "VALUES (%s,'hit','test')", (pid,))
    db["conn"].commit()
    assert recheck(db["conn"], _report(db), AS_OF, league=db["league"], apply=True)["voids"] == []
    assert _grades(db, mid)[pid][0] == "hit"
