"""
Near-kickoff injury re-check for NFL player props (Todoist 6hhrVmC7HwQGQvj7, ADR-022 "not done" list).

The slate locks 3 days before kickoff, but game-status designations (Out / Doubtful) mostly arrive Friday for a
Sunday game, so most slated players had no status when they were slated. This re-reads the injury report and VOIDS
the still-ungraded player props of any player now listed Out (and, under the default policy, Doubtful) for the
game's week.

Never deletes or edits a prediction (ADR-002/ADR-008): a void is a new prediction_grades row whose void_reason says
why and when the report was read. A voided prediction is not re-slated: a fixture is only regenerated when it has
no live prediction, and the slate's own injury gate keeps the player out anyway. Questionable, practice-only and
missing statuses never void anything. nflverse rows carry no publication time, so the only honest "as of" is when
WE read the report; it is written into every reason.
"""
from datetime import datetime

from models.nfl_player_props import DOUBTFUL_POLICY, injury_exclusions, week_from_game_id

GRADER_VERSION = "nfl-injury-recheck-1.0"
DEFAULT_HOURS_AHEAD = 96   # a little beyond the 3-day slate window

RECHECK_SQL = """
SELECT p.prediction_id, m.match_id, m.external_ref, pl.nfl_player_id
FROM futbol.predictions p
JOIN futbol.matches m ON m.match_id = p.match_id
JOIN futbol.seasons s ON s.season_id = m.season_id
JOIN futbol.leagues l ON l.league_id = s.league_id
JOIN futbol.players pl ON pl.player_id = p.subject_player_id
LEFT JOIN futbol.prediction_grades g ON g.prediction_id = p.prediction_id
WHERE g.prediction_id IS NULL
  AND l.code = %s
  AND m.status = 'scheduled'
  AND m.kickoff_utc > now()
  AND m.kickoff_utc < now() + (%s || ' hours')::interval
  AND pl.nfl_player_id IS NOT NULL
ORDER BY m.kickoff_utc, p.prediction_id
"""


def plan_injury_voids(predictions, report, as_of: datetime,
                      doubtful_policy: str = DOUBTFUL_POLICY) -> list[tuple[int, str]]:
    """(prediction_id, void_reason) for every prediction whose player the report lists Out/Doubtful for that
    game's week. ``predictions``: mappings with prediction_id, external_ref ('nflverse:<game_id>') and
    nfl_player_id. Pure: no I/O."""
    by_week: dict[int, dict[str, str]] = {}
    plan = []
    for p in predictions:
        gsis, ref = p.get("nfl_player_id"), p.get("external_ref")
        if not gsis or not ref or ":" not in ref:
            continue
        week = week_from_game_id(ref.split(":", 1)[1])
        if week is None:
            continue
        if week not in by_week:
            by_week[week] = injury_exclusions(report, week, as_of=as_of, doubtful_policy=doubtful_policy)
        reason = by_week[week].get(gsis)
        if reason:
            plan.append((p["prediction_id"], f"Injury re-check before kickoff: {reason}; "
                                              f"slated before this designation was known"))
    return plan


def recheck(conn, report, as_of: datetime, league: str = "NFL", hours_ahead: float = DEFAULT_HOURS_AHEAD,
            apply: bool = False, doubtful_policy: str = DOUBTFUL_POLICY) -> dict:
    """Plan (and, with apply=True, write) the voids. Returns {'candidates', 'voids', 'applied'}."""
    with conn.cursor() as cur:
        cur.execute(RECHECK_SQL, (league, str(hours_ahead)))
        cols = ("prediction_id", "match_id", "external_ref", "nfl_player_id")
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        voids = plan_injury_voids(rows, report, as_of, doubtful_policy)
        applied = 0
        if apply and voids:
            cur.executemany(
                """INSERT INTO futbol.prediction_grades
                       (prediction_id, outcome, actual_value, graded_at, grader_version, void_reason)
                   VALUES (%s, 'void', NULL, now(), %s, %s)""",
                [(pid, GRADER_VERSION, reason) for pid, reason in voids])
            applied = len(voids)
        if apply:
            conn.commit()
    return {"candidates": len(rows), "voids": voids, "applied": applied}
