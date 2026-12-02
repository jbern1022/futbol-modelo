"""
NFL player props -- QB passing/RB rushing/WR+TE receiving yards,
receptions, and anytime-TD. Combines two
real signals rather than a single rolling average (see the design
discussion that preceded this file): a depth-chart gate decides WHO
gets a prediction at all, and a recency-weighted rolling average over
that player's own game log decides the number.

Why both are needed, not just one: a flat rolling average over a
player's last N games (the NBA player-points approach) reacts slowly
to a real role change -- if a starting RB went down in week 6, week 7's
backup would still be diluted by 6 games of bench-level rushing yards
in his own rolling window (or worse, the model would still be trying
to predict the INJURED starter, since a game-count presence check like
NBA's has no way to know he's out). nflverse publishes the actual,
real depth chart every week -- using it to decide who's RB1 this week
is a fact, not an inference from history.

    depth = current_depth_chart(season)
    eligible = depth.get(("BUF", "QB"))   # -> ['00-0034857'] (Josh Allen)
    stats = rolling_yardage_stats(cur, player_id, "rushing_yards", before)
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

from scipy.stats import norm

from predictions.slate_window import nfl_reserve_reason

MIN_GAMES = 4           # fewer than this and recency-weighting has nothing to weight
ROLLING_WINDOW = 8       # most recent N games
# Floor sigma, per stat -- NOT one constant across every column. Yards
# and receptions are on wildly different scales (a player might average
# 60 receiving yards but 5 receptions); a single 15.0 floor tuned for
# yardage would make the receptions model nearly useless (sigma of 15
# catches on a stat that rarely exceeds 12 flattens every prediction
# toward "anything is plausible"). Caught before it shipped, not after.
FALLBACK_SIGMA_BY_COLUMN = {
    "passing_yards": 15.0, "rushing_yards": 15.0, "receiving_yards": 15.0,
    "receptions": 2.0,
}
# Exponential recency weights, most recent game first -- roughly halves
# the influence of a game every 2 games back, so a real role or
# game-plan change shows up in 2-3 weeks instead of needing the whole
# rolling window to turn over.
RECENCY_DECAY = 0.75

ROLLING_YARDAGE_SQL = """
SELECT {column}
FROM futbol.player_match_stats_nfl pms
JOIN futbol.matches m ON m.match_id = pms.match_id
WHERE pms.player_id = %s AND m.status = 'final' AND {column} IS NOT NULL
  AND m.kickoff_utc < %s
ORDER BY m.kickoff_utc DESC
LIMIT %s
"""

# depth_team '1' = starter. RB includes '2' as well as '1' -- committee
# backfields are common enough that the primary backup is worth a
# prediction too; QB does not, since an NFL backup QB who actually
# plays meaningful snaps means the starter is hurt (a real, rarer
# in-week event this snapshot won't reliably catch anyway). WR goes to
# '3' -- verified directly against a live depth chart: every team lists
# a real WR1/WR2/WR3, and 3-receiver sets are base personnel in the
# modern NFL, not a rotational exception the way RB3 would be. TE stays
# at '1' only -- TE2 snaps are mostly blocking/2-TE run sets, not
# receiving usage worth a prediction.
DEPTH_RANKS_BY_POSITION = {
    "QB": ("1",), "RB": ("1", "2"), "WR": ("1", "2", "3"), "TE": ("1",),
}

_YARDAGE_COLUMNS = ("passing_yards", "rushing_yards", "receiving_yards")
# receptions is a small-count discrete stat (typically 0-12), more
# naturally Poisson than Normal -- reusing the Normal framework here
# anyway (rather than a second model shape) matches this file's
# existing approach for every other stat, and FALLBACK_SIGMA already
# exists as a safety net against a too-narrow Normal fit; flagged
# explicitly as an approximation, not asserted to be the ideal model.
_COUNT_COLUMNS = ("receptions",)


def rolling_yardage_stats(cur, player_id: int, column: str, before: datetime) -> dict | None:
    if column not in _YARDAGE_COLUMNS + _COUNT_COLUMNS:
        raise ValueError(f"unexpected column: {column!r}")
    cur.execute(ROLLING_YARDAGE_SQL.format(column=column), (player_id, before, ROLLING_WINDOW))
    rows = [r[0] for r in cur.fetchall()]
    if len(rows) < MIN_GAMES:
        return None

    weights = [RECENCY_DECAY ** i for i in range(len(rows))]
    total_weight = sum(weights)
    weighted_avg = sum(w * v for w, v in zip(weights, rows)) / total_weight
    weighted_var = sum(w * (v - weighted_avg) ** 2 for w, v in zip(weights, rows)) / total_weight
    sigma = max(weighted_var ** 0.5, FALLBACK_SIGMA_BY_COLUMN[column])
    return {"avg_yards": weighted_avg, "sigma": sigma, "n_games": len(rows)}


def prob_over(avg_yards: float, sigma: float, line: float) -> float:
    return float(1 - norm.cdf(line, loc=avg_yards, scale=sigma))


def candidate_lines(avg_yards: float, sigma: float,
                    z_offsets: tuple[float, ...] = (-0.7, -0.4, 0.4, 0.7)) -> list[float]:
    """Half-point lines in units of the player's OWN rolling sigma --
    same reasoning as nba_player_points.py's candidate_lines()."""
    lines = []
    for z in z_offsets:
        raw = avg_yards + z * sigma
        line = round(raw * 2) / 2
        if line == round(line):
            line += 0.5
        if line > 0:
            lines.append(line)
    return lines


# PLAYER_ANYTIME_TD -- genuinely different mechanic from the yardage
# over/under markets above: "will this player score at least one TD",
# not a line to beat. Modeled as a Poisson process (standard treatment
# for anytime-TD markets in real sports analytics): a recency-weighted
# rolling TD rate gives lambda (expected TDs this game), and
# P(>=1 TD) = 1 - exp(-lambda) is the Poisson survival function at 0.
TD_ROLLING_SQL = """
SELECT (COALESCE(rushing_tds, 0) + COALESCE(receiving_tds, 0)) AS tds
FROM futbol.player_match_stats_nfl pms
JOIN futbol.matches m ON m.match_id = pms.match_id
WHERE pms.player_id = %s AND m.status = 'final'
  AND (rushing_tds IS NOT NULL OR receiving_tds IS NOT NULL)
  AND m.kickoff_utc < %s
ORDER BY m.kickoff_utc DESC
LIMIT %s
"""


def rolling_td_rate(cur, player_id: int, before: datetime) -> dict | None:
    cur.execute(TD_ROLLING_SQL, (player_id, before, ROLLING_WINDOW))
    rows = [r[0] for r in cur.fetchall()]
    if len(rows) < MIN_GAMES:
        return None

    weights = [RECENCY_DECAY ** i for i in range(len(rows))]
    total_weight = sum(weights)
    lam = sum(w * v for w, v in zip(weights, rows)) / total_weight
    return {"lambda": lam, "n_games": len(rows)}


def prob_anytime_td(lam: float) -> float:
    return 1.0 - math.exp(-lam)


def current_depth_chart(season: int) -> dict[tuple[str, str], list[str]]:
    """(team_abbr, position) -> [nfl_player_id, ...] at the ranks that
    matter for this project's two markets.

    nfl_data_py returns two genuinely different shapes depending on the
    season: a completed season gets the archived weekly format (season,
    week, club_code, position, depth_team); the CURRENT/upcoming season
    -- exactly the case that matters for generating real predictions --
    gets a live, continuously-scraped snapshot instead (dt, team,
    pos_abb, pos_rank, no week column at all). Verified directly: pulling
    season=2026 before that season has a single game played returns the
    live-snapshot shape. Both are handled here rather than assuming the
    archived shape and silently returning nothing for the season this
    is actually needed for."""
    import nfl_data_py as nfl
    df = nfl.import_depth_charts([season])

    if "week" in df.columns:
        df = df[df["week"] == df["week"].max()]
        team_col, position_col, rank_col = "club_code", "position", "depth_team"
    else:
        # The live snapshot format repeats every past scrape (a new "dt"
        # each time nflverse re-scraped) in the same dataframe -- found
        # by inspecting real output: Josh Allen's own row appeared over
        # 300 times for one team/position before this filter was added.
        df = df[df["dt"] == df["dt"].max()]
        team_col, position_col, rank_col = "team", "pos_abb", "pos_rank"

    chart: dict[tuple[str, str], list[str]] = {}
    for _, row in df.iterrows():
        position = row[position_col]
        ranks = DEPTH_RANKS_BY_POSITION.get(position)
        if ranks is None or str(row[rank_col]) not in ranks or not row["gsis_id"]:
            continue
        key = (row[team_col], position)
        chart.setdefault(key, []).append(row["gsis_id"])
    return chart


def current_roster_status(season: int) -> dict[str, tuple[str, str]]:
    """gsis_id -> (status, status_description_abbr) from the latest
    nflverse weekly roster. Unlike the depth chart, the roster carries
    reserve-list designations (RES + R01 = IR, R04 = PUP, R05 = NFI), so
    it catches a player the depth chart still lists. Weekly rosters call
    the gsis id ``player_id``."""
    from ingestion.nfl_schedule import import_weekly_rosters  # nfl_data_py's version reads a dead URL
    r = import_weekly_rosters([season])
    r = r[r["week"] == r["week"].max()]
    return {row.player_id: (row.status, row.status_description_abbr)
            for row in r.itertuples() if row.player_id}


def reserved_players(roster: dict[str, tuple[str, str]]) -> dict[str, str]:
    """gsis_id -> reason, for every player on a reserve list."""
    out = {}
    for gsis_id, (status, code) in roster.items():
        reason = nfl_reserve_reason(status, code)
        if reason:
            out[gsis_id] = reason
    return out


def depth_roster_disagreement(depth_chart: dict[tuple[str, str], list[str]],
                              reserved: dict[str, str]) -> list[tuple[str, str, str]]:
    """(team, position, gsis_id) for each depth-chart player the roster
    puts on a reserve list -- the cases this gate exists to catch."""
    return [(team, position, gsis_id)
            for (team, position), ids in sorted(depth_chart.items())
            for gsis_id in ids if gsis_id in reserved]


# --- Injury-report gate (Todoist 6hhrVmC7HwQGQvj7) -------------------------------------
# The roster gate above catches players on a reserve list. The weekly injury
# report adds the game-day designations: nflverse ``import_injuries`` rows carry
# ``gsis_id``, ``team``, ``week``, ``report_status`` (Out / Doubtful / Questionable;
# empty while only practice participation is known) and ``report_primary_injury``.
# Rules, decided up front: only Out and Doubtful are excluded; Questionable stays in
# (about half of Questionable players play, so dropping them would remove real
# candidates and a lower-confidence flag is a separate change); a missing or
# practice-only row excludes nobody; any failure to load the report falls back to
# the roster gate alone with a visible warning (same fail-open rule as the roster
# gate). Slates lock 3 days out, so a game's status is often not yet published when
# it is slated; this gate therefore only helps where the report already says Out or
# Doubtful, and a re-check in the props final pass (within 2h of kickoff) is the
# follow-up that closes the gap.
INJURY_EXCLUDED_STATUSES = frozenset({"out", "doubtful"})   # kept for callers; see doubtful_policy below

# Doubtful policy (owner approval 2026-10-25: "Out excluded; Doubtful handled as a separate documented policy
# with as-of timestamps"). Two policies, chosen explicitly and recorded with every exclusion:
#   "exclude" (default): a player listed Doubtful for the game's week is skipped, like Out. Evidence
#       (read-only, 2026-11-08, nflverse injuries against our NFL player stats, regular-season weeks of 2024 and
#       2026): 0 of 233 Doubtful and 0 of 1,679 Out players appear in the game's stats, against 15% of 2,054
#       Questionable. The stats table holds recorded lines only, so "appears" understates real play, and no
#       Doubtful player showing up in 233 is a statement about this table, not a general rate.
#   "keep": only Out is skipped. For comparison or if the evidence changes.
# AS-OF: nflverse rows carry no publication timestamp, so the only honest as-of is when WE read the report.
# The slate records that moment (UTC) in every exclusion reason; a designation published after it is not
# known to that slate. Questionable, practice-only and missing statuses never exclude anyone.
DOUBTFUL_POLICY = "exclude"
DOUBTFUL_POLICIES = ("exclude", "keep")


def excluded_statuses(doubtful_policy: str = DOUBTFUL_POLICY) -> frozenset[str]:
    if doubtful_policy not in DOUBTFUL_POLICIES:
        raise ValueError(f"doubtful_policy must be one of {DOUBTFUL_POLICIES}, got {doubtful_policy!r}")
    return frozenset({"out", "doubtful"}) if doubtful_policy == "exclude" else frozenset({"out"})


def week_from_game_id(game_id: str | None) -> int | None:
    """Regular-season week from an nflverse game id such as ``2026_05_TB_CAR``."""
    try:
        return int(str(game_id).split("_")[1])
    except (IndexError, ValueError):
        return None


def injury_exclusions(rows, week: int | None, as_of: datetime | None = None,
                      doubtful_policy: str = DOUBTFUL_POLICY) -> dict[str, str]:
    """gsis_id -> reason for every player the injury report lists as Out (and, under the default policy,
    Doubtful) for ``week``. ``rows`` is any iterable of mappings with the nflverse column names; rows for
    other weeks, with no game status, or Questionable are ignored. If a player has several rows for the
    week the most restrictive wins. ``as_of`` is when the report was read; it is written into each reason."""
    if week is None:
        return {}
    statuses = excluded_statuses(doubtful_policy)
    stamp = f" (report read {as_of.astimezone(timezone.utc):%Y-%m-%d %H:%MZ})" if as_of else ""
    out: dict[str, str] = {}
    for r in rows:
        gsis_id, status = r.get("gsis_id"), r.get("report_status")
        if not gsis_id or not isinstance(status, str) or r.get("week") != week:
            continue
        if status.strip().lower() not in statuses:
            continue
        injury = r.get("report_primary_injury")
        label = status.strip().title() + (f" ({injury})" if isinstance(injury, str) and injury.strip() else "")
        if status.strip().lower() == "out" or gsis_id not in out:
            out[gsis_id] = f"listed {label} on the week {week} injury report{stamp}"
    return out


def current_injury_report(season: int) -> list[dict]:
    """The season's injury report as plain dict rows (nflverse import_injuries)."""
    import nfl_data_py as nfl
    df = nfl.import_injuries([season])
    cols = [c for c in ("gsis_id", "week", "report_status", "report_primary_injury") if c in df.columns]
    return df[cols].to_dict("records")


def safe_injury_report(loader, season: int) -> tuple[list[dict] | None, str | None]:
    """(rows, warning). Never raises: a failure returns (None, message)."""
    try:
        return list(loader(season)), None
    except Exception as exc:  # noqa: BLE001 -- fail open, but never silently
        return None, f"injury-report gate unavailable ({exc!r}); using the roster gate alone"
