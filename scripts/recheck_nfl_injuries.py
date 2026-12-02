"""
Re-check the NFL injury report against already-slated player props and void the ones whose player is now
Out/Doubtful for the game's week (Todoist 6hhrVmC7HwQGQvj7; see src/predictions/injury_recheck.py).

    python scripts/recheck_nfl_injuries.py            # dry run: prints the plan, writes nothing
    python scripts/recheck_nfl_injuries.py --apply    # writes append-only void rows

Fails OPEN like the slate's gate: if the injury report cannot be read, nothing is voided, but the run exits
non-zero (and is recorded as failed) so the gap is visible instead of silent.
"""
import argparse
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import psycopg2

from models.nfl_player_props import (DOUBTFUL_POLICIES, DOUBTFUL_POLICY, current_injury_report,
                                     safe_injury_report)
from ops.json_logging import configure_json_logging
from ops.pipeline_run import track_run
from predictions.injury_recheck import DEFAULT_HOURS_AHEAD, recheck

DSN = os.environ.get("FUTBOL_DSN", "host=futbol-db dbname=futbol user=futbol")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int, default=2026)
    ap.add_argument("--hours-ahead", type=float, default=DEFAULT_HOURS_AHEAD)
    ap.add_argument("--doubtful-policy", choices=DOUBTFUL_POLICIES, default=DOUBTFUL_POLICY)
    ap.add_argument("--apply", action="store_true", help="write the void rows (default: dry run)")
    args = ap.parse_args()
    log = configure_json_logging("recheck_nfl_injuries")

    with track_run(f"nfl_injury_recheck:{args.season}") as set_rows_written:
        report, warning = safe_injury_report(current_injury_report, args.season)
        if report is None:
            log.error("injury report unavailable; nothing voided", extra={"warning": warning})
            raise SystemExit(f"injury report unavailable: {warning}")
        as_of = datetime.now(timezone.utc)
        conn = psycopg2.connect(DSN)
        try:
            result = recheck(conn, report, as_of, hours_ahead=args.hours_ahead, apply=args.apply,
                             doubtful_policy=args.doubtful_policy)
        finally:
            conn.close()
        log.info("nfl injury re-check", extra={
            "candidates": result["candidates"], "to_void": len(result["voids"]),
            "applied": result["applied"], "dry_run": not args.apply})
        for pid, reason in result["voids"]:
            print(f"  prediction {pid}: {reason}")
        print(f"{result['candidates']} slated player prop(s) checked, {len(result['voids'])} to void"
              + ("" if args.apply else " (dry run -- pass --apply to void)"))
        set_rows_written(result["applied"])


if __name__ == "__main__":
    main()
