"""
Grade final matches' SHADOW (challenger) predictions with the ledger's own grader
(Todoist 6hqqP99w59C6F7vf, ADR-021, migration 0047).

Shadow rows live in futbol.shadow_predictions / shadow_prediction_grades, tables no public reader queries. This
script is the shadow counterpart of auto_grade.py and shares its observed-stat lookup and grade_prediction, so a
challenger is judged by exactly the champion's rules.

NOT scheduled: there is no CronJob for it, and until migration 0047 is applied to production and a challenger is
registered it has nothing to do. A dry run (default) opens the database read-only and reports what it would grade;
--execute writes grades (append-only; a grade cannot be changed afterwards).

    python scripts/grade_shadow_predictions.py            # dry run
    python scripts/grade_shadow_predictions.py --execute
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import psycopg2

from auto_grade import (DSN, NFL_PLAYER_STAT_COLUMN, PLAYER_STAT_COLUMN, TEAM_STAT_COLUMN,
                        fetch_observed)
from evaluation.shadow import UNGRADED_SHADOW_SQL, grade_shadow_predictions

NEEDS_STATS = set(TEAM_STAT_COLUMN) | set(PLAYER_STAT_COLUMN) | set(NFL_PLAYER_STAT_COLUMN)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="write grades (default: dry run, read-only session)")
    args = ap.parse_args()
    conn = psycopg2.connect(DSN)
    conn.set_session(readonly=not args.execute)
    try:
        if not args.execute:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('futbol.shadow_predictions')")
                if cur.fetchone()[0] is None:
                    print("futbol.shadow_predictions does not exist: migration 0047 is not applied. Nothing to do.")
                    return
                cur.execute(f"SELECT count(*) FROM ({UNGRADED_SHADOW_SQL}) q")
                print(f"DRY RUN: {cur.fetchone()[0]} shadow predictions on final matches are ungraded. "
                      f"Nothing written; re-run with --execute to grade them.")
            return
        res = grade_shadow_predictions(conn, fetch_observed, NEEDS_STATS)
        print(f"graded {res['graded']} (void {res['void']}), skipped {res['skipped_no_stats']} with no stats yet")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
