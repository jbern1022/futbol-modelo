"""
Incremental refresh of futbol.team_fixtures (Todoist 6hf57M7W6CgXjH77).

scripts/backfill_team_fixtures.py fills history once; nothing kept it current, so fixtures stayed at whatever
status they had when fetched (206 past-dated rows were still 'NS' on 2026-12-01). This re-fetches each tracked
team's CURRENT season (highest season label per soccer league) from API-Football's /fixtures?team=&season=,
the same call and the same parsing and upsert as the backfill, so it also picks up newly scheduled cup and
continental fixtures and updates kickoff/status/venue on rows we already hold. Idempotent.

Cost: one API call per team (about 142 on 2026-12-01), roughly a minute. One team failing is recorded and the
rest still run; the exit code is non-zero if any team failed, or if there were no teams at all (a silent no-op
would look healthy).

    python scripts/refresh_team_fixtures.py            # writes
    python scripts/refresh_team_fixtures.py --dry-run  # calls the API, writes nothing
    python scripts/refresh_team_fixtures.py --league EPL
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Callable

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from backfill_team_fixtures import UPSERT_SQL, rows_for_team  # noqa: E402

log = logging.getLogger(__name__)

TEAMS_SQL = """
SELECT DISTINCT t.team_id, t.api_football_id, l.code, s.label
FROM futbol.matches m
JOIN futbol.seasons s ON s.season_id = m.season_id
JOIN futbol.leagues l ON l.league_id = s.league_id
JOIN futbol.teams t ON t.team_id IN (m.home_team_id, m.away_team_id)
WHERE l.sport = 'soccer' AND NOT l.is_international AND t.api_football_id IS NOT NULL
  AND l.code = %s AND s.label = %s
"""
SEASONS_SQL = """
SELECT l.code, s.label FROM futbol.seasons s JOIN futbol.leagues l ON l.league_id = s.league_id
WHERE l.sport = 'soccer' AND NOT l.is_international
"""


def current_labels(rows: list[tuple[str, str]]) -> dict[str, str]:
    """Highest season label per league. Labels sort correctly as text ('2026-27' > '2025-26', '2026' > '2025');
    seasons.start_date/end_date are not populated, so they cannot be used."""
    out: dict[str, str] = {}
    for code, label in rows:
        if code not in out or label > out[code]:
            out[code] = label
    return out


def refresh(cur, teams: list[tuple[int, int, str, str]], fetch: Callable[[dict], list],
            dry_run: bool = False) -> dict:
    """teams: (team_id, api team id, league code, season label). `fetch` takes the /fixtures params and returns
    the API 'response' list (it raises on failure). Never raises for one team: failures are collected."""
    rows_total, failed = 0, []
    for team_id, api_team_id, league, label in teams:
        try:
            fixtures = fetch({"team": api_team_id, "season": int(label[:4])})
            rows = rows_for_team(team_id, api_team_id, fixtures)
        except Exception as exc:  # noqa: BLE001 - one bad team must not stop the rest
            log.warning("team %s (%s %s) failed: %s", team_id, league, label, exc)
            failed.append((team_id, league, type(exc).__name__))
            continue
        rows_total += len(rows)
        if rows and not dry_run:
            cur.executemany(UPSERT_SQL, rows)
    return {"teams": len(teams), "rows": rows_total, "failed": failed}


def exit_code(summary: dict) -> int:
    if summary["teams"] == 0:
        raise RuntimeError("refresh_team_fixtures found no teams to refresh; refusing to report success")
    return 1 if summary["failed"] else 0


def main() -> None:
    import psycopg2

    from ingestion.api_football import _get, _session
    from ops.pipeline_run import DSN, track_run

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--league", help="only this league code, e.g. EPL")
    ap.add_argument("--dry-run", action="store_true", help="call the API, write nothing")
    args = ap.parse_args()

    with track_run("refresh_team_fixtures") as set_rows:
        conn = psycopg2.connect(DSN)
        try:
            with conn.cursor() as cur:
                cur.execute(SEASONS_SQL)
                labels = current_labels(cur.fetchall())
                teams = []
                for code, label in sorted(labels.items()):
                    if args.league and code != args.league:
                        continue
                    cur.execute(TEAMS_SQL, (code, label))
                    teams.extend(cur.fetchall())
                session = _session()
                summary = refresh(cur, teams, lambda p: _get(session, "fixtures", p), dry_run=args.dry_run)
            if args.dry_run:
                conn.rollback()
            else:
                conn.commit()
        finally:
            conn.close()
        set_rows(summary["rows"])
        log.info("refresh_team_fixtures: %d teams, %d fixtures%s, %d failed %s", summary["teams"], summary["rows"],
                 " (dry run, nothing written)" if args.dry_run else "", len(summary["failed"]), summary["failed"])
        code = exit_code(summary)
        if code:
            raise RuntimeError(f"{len(summary['failed'])} team(s) failed: {summary['failed']}")


if __name__ == "__main__":
    main()
