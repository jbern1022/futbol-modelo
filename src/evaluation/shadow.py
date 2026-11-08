"""
Shadow (challenger) predictions: write, grade, and load matched rows for head-to-head
(Todoist 6hqqP99w59C6F7vf, ADR-021, migration 0047).

Shadow rows live in futbol.shadow_predictions / shadow_prediction_grades, tables NO public reader
queries, so a challenger cannot reach the site, the scorecard, calibration, bankroll or the API. The
database accepts a shadow row only for a registered, still-active challenger and only before kickoff.

Nothing calls these functions from a job yet: no CronJob writes or grades shadows, and no model is
registered. Reading is read-only and safe to run against production.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from grading.grader import grade_prediction

GRADER_VERSION = "shadow-v1"


def record_shadow_prediction(conn, *, match_id: int, model_version_id: int, market: str, probability: float,
                             side: str | None = None, line: float | None = None,
                             subject_team_id: int | None = None, subject_player_id: int | None = None,
                             context: dict | None = None) -> int:
    """Insert one shadow prediction and commit. The database refuses an unregistered challenger and a
    row locked at or after kickoff (psycopg2.Error)."""
    from psycopg2.extras import Json
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO futbol.shadow_predictions
                   (match_id, model_version_id, market, subject_team_id, subject_player_id, side, line,
                    probability, context)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING shadow_prediction_id""",
            (match_id, model_version_id, market, subject_team_id, subject_player_id, side, line,
             probability, Json(context) if context is not None else None))
        sid = cur.fetchone()[0]
    conn.commit()
    return sid


UNGRADED_SHADOW_SQL = """
SELECT p.shadow_prediction_id, p.match_id, p.market, p.side, p.line, p.subject_team_id, p.subject_player_id,
       m.status, m.home_score, m.away_score
FROM futbol.shadow_predictions p
JOIN futbol.matches m USING (match_id)
LEFT JOIN futbol.shadow_prediction_grades g USING (shadow_prediction_id)
WHERE g.shadow_prediction_id IS NULL AND m.status = 'final'
"""


def grade_shadow_predictions(conn, fetch_observed: Callable, needs_stats_markets: set[str]) -> dict:
    """Grade final matches' shadow predictions with the SAME grade_prediction the ledger uses, so a
    challenger is judged by exactly the champion's rules. `fetch_observed(cur, market, match_id,
    subject_team_id, subject_player_id)` is auto_grade.fetch_observed; a prediction whose stats are not
    in yet is skipped and retried on the next run."""
    graded = voided = skipped = 0
    with conn.cursor() as cur:
        cur.execute(UNGRADED_SHADOW_SQL)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        for row in rows:
            match = {"status": row["status"], "home_score": row["home_score"], "away_score": row["away_score"]}
            pred = {"market": row["market"], "side": row["side"], "line": row["line"]}
            stats = {}
            if row["market"] in needs_stats_markets:
                stats = fetch_observed(cur, row["market"], row["match_id"], row["subject_team_id"],
                                       row["subject_player_id"])
                if not stats:
                    skipped += 1
                    continue
            outcome, actual = grade_prediction(pred, match, stats)
            cur.execute("""INSERT INTO futbol.shadow_prediction_grades
                               (shadow_prediction_id, outcome, actual_value, graded_at, grader_version)
                           VALUES (%s,%s,%s,%s,%s)""",
                        (row["shadow_prediction_id"], outcome, actual, datetime.now(timezone.utc),
                         GRADER_VERSION))
            graded += 1
            voided += outcome == "void"
    conn.commit()
    return {"graded": graded, "void": voided, "skipped_no_stats": skipped}


def _key(r) -> tuple:
    # match_id, market, line, side, subject team, subject player: the same prediction across versions.
    return (r[0], r[1], None if r[2] is None else float(r[2]), r[3], r[4], r[5])


def champion_rows(conn, league: str, market: str, model_version_id: int) -> list[dict]:
    """Graded (non-void) ledger predictions of a model version for one league/market, as head-to-head
    rows. Read-only."""
    with conn.cursor() as cur:
        cur.execute("""SELECT p.match_id, p.market, p.line, p.side, p.subject_team_id, p.subject_player_id,
                              p.probability::float, (g.outcome = 'hit')::int, p.locked_at
                       FROM futbol.predictions p
                       JOIN futbol.prediction_grades g USING (prediction_id)
                       JOIN futbol.matches m USING (match_id)
                       JOIN futbol.seasons s USING (season_id)
                       JOIN futbol.leagues l USING (league_id)
                       WHERE l.code = %s AND p.market = %s AND p.model_version_id = %s AND g.outcome <> 'void'""",
                    (league, market, model_version_id))
        rows = cur.fetchall()
    return [{"key": _key(r), "cluster": r[0], "p": r[6], "hit": r[7], "locked_at": r[8]} for r in rows]


def challenger_rows(conn, league: str, market: str, model_version_id: int) -> list[dict]:
    """The same for a challenger's shadow predictions. Read-only."""
    with conn.cursor() as cur:
        cur.execute("""SELECT p.match_id, p.market, p.line, p.side, p.subject_team_id, p.subject_player_id,
                              p.probability::float, (g.outcome = 'hit')::int, p.locked_at
                       FROM futbol.shadow_predictions p
                       JOIN futbol.shadow_prediction_grades g USING (shadow_prediction_id)
                       JOIN futbol.matches m USING (match_id)
                       JOIN futbol.seasons s USING (season_id)
                       JOIN futbol.leagues l USING (league_id)
                       WHERE l.code = %s AND p.market = %s AND p.model_version_id = %s AND g.outcome <> 'void'""",
                    (league, market, model_version_id))
        rows = cur.fetchall()
    return [{"key": _key(r), "cluster": r[0], "p": r[6], "hit": r[7], "locked_at": r[8]} for r in rows]


def graded_shadow_count(conn, league: str, market: str, model_version_id: int) -> int:
    """Eligible live graded predictions for the 1,250 gate: graded, non-void, locked before kickoff."""
    return len(challenger_rows(conn, league, market, model_version_id))
