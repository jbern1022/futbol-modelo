"""
Propose city-level coordinates for every tracked team's home ground (Todoist 6hf57M7W6CgXjH77, 6hf54j2hMP87xjR7).

futbol.team_venues holds 29 MLS venues. Travel distance for the rest needs the other clubs. The home venue is read
from futbol.team_fixtures (migration 0048): each team's most frequent venue over its HOME fixtures in its own
domestic league. The city is geocoded with Open-Meteo's free geocoding API, the method backfill_team_venues.py
already uses, and the result is CITY-LEVEL (the stadium itself is not located): fine for distances of hundreds of
km, wrong for anything finer.

Default is a DRY RUN: reads the database (read-only session), calls Open-Meteo, writes a CSV proposal to --out and
prints the cases that need a human look. --execute inserts only teams that have no team_venues row yet (never
overwrites).

    python scripts/geocode_team_venues.py --out /path/venue_proposal.csv
    python scripts/geocode_team_venues.py --from-csv /path/venue_proposal.csv --execute

Open-Meteo's free API is for non-commercial use and asks for attribution (CC BY 4.0); the coordinates are used
internally for features and are not published.
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import time

import psycopg2
import requests

DSN = os.environ.get("FUTBOL_DSN", "host=futbol-db dbname=futbol user=futbol")
OPEN_METEO = "https://geocoding-api.open-meteo.com/v1/search"
DOMESTIC = {"Premier League": ("GB", "England"), "Serie A": ("IT", "Italy"), "La Liga": ("ES", "Spain"),
            "Bundesliga": ("DE", "Germany"), "Major League Soccer": ("US", "USA")}
CA_REGIONS = ("quebec", "ontario", "british columbia", "alberta")
AMBIGUOUS_KM = 30.0
MIN_POPULATION = 20_000   # a match below this is probably a hamlet that shares the name, not the club's city
# Native or API spellings the geocoder does not find under that name (checked against Open-Meteo 2026-11-08).
ALIASES = {"la coruna": "A Coruña", "roma": "Rome", "iruñea": "Pamplona", "venezia": "Venice", "firenze": "Florence",
           "genova": "Genoa", "milano": "Milan", "napoli": "Naples", "palma de mallorca": "Palma",
           "villarreal": "Vila-real",     # the Spanish town; plain "Villarreal" resolved 626 km away
           "brentford": "London", "falmer": "Brighton"}    # suburb/village inside the club's city-level catchment
# Small places confirmed to be the right place (checked against the stadium), so the floor must not flag them.
ACCEPTED_SMALL = {"spiesen-elversberg"}

HOME_VENUE_SQL = """
SELECT f.team_id, t.name, f.competition, f.venue_name, f.venue_city, count(*) AS n, max(f.kickoff_utc) AS last_seen
FROM futbol.team_fixtures f JOIN futbol.teams t ON t.team_id = f.team_id
WHERE f.is_home AND f.competition = ANY(%s) AND f.venue_name IS NOT NULL AND f.venue_city IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM futbol.team_venues v WHERE v.team_id = f.team_id)
GROUP BY 1, 2, 3, 4, 5
"""


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))


def home_venues(rows: list[tuple]) -> dict[int, dict]:
    """team_id -> its most frequent (venue, city) over home domestic fixtures; ties go to the most recent."""
    best: dict[int, dict] = {}
    for team_id, name, comp, venue, city, n, last in rows:
        cur = best.get(team_id)
        if cur is None or (n, last) > (cur["n"], cur["last"]):
            best[team_id] = {"team_id": team_id, "team": name, "competition": comp, "venue": venue, "city": city,
                             "n": n, "last": last}
    return best


COUNTRY_NAME = {"GB": "England", "IT": "Italy", "ES": "Spain", "DE": "Germany", "US": "USA", "CA": "Canada"}


def country_code(competition: str, city: str) -> str:
    iso = DOMESTIC[competition][0]
    if iso == "US" and any(r in city.lower() for r in CA_REGIONS):
        return "CA"
    return iso


def choose(results: list[dict], iso: str, region: str | None) -> tuple[dict | None, int, float]:
    """(best candidate, number of candidates in the country, spread in km between the top two kept candidates).
    Country is filtered client-side (Open-Meteo's own filter is unreliable, see backfill_team_venues.py); a region
    ("Texas") narrows further when present; among what is left the most populous place wins."""
    cands = [r for r in results if r.get("country_code") == iso]
    if region:
        narrowed = [r for r in cands if region.lower() in (r.get("admin1") or "").lower()]
        cands = narrowed or cands
    if not cands:
        return None, 0, 0.0
    cands = sorted(cands, key=lambda r: -(r.get("population") or 0))
    spread = 0.0 if len(cands) < 2 else haversine_km(cands[0]["latitude"], cands[0]["longitude"],
                                                      cands[1]["latitude"], cands[1]["longitude"])
    return cands[0], len(cands), spread


def city_and_region(city: str) -> tuple[str, str | None]:
    parts = [p.strip() for p in city.split(",")]
    return ALIASES.get(parts[0].lower(), parts[0]), (parts[1] if len(parts) > 1 else None)


def status(best: dict, n: int, spread_km: float) -> str:
    """OK, or why a human should look. A small place is flagged before ambiguity: a wrong hamlet is the worse error."""
    if (best.get("population") or 0) < MIN_POPULATION and (best.get("name") or "").lower() not in ACCEPTED_SMALL:
        return "LOW_POPULATION"
    return "AMBIGUOUS" if spread_km > AMBIGUOUS_KM and n > 1 else "OK"


def geocode(session: requests.Session, venue: dict) -> dict:
    name, region = city_and_region(venue["city"])
    iso = country_code(venue["competition"], venue["city"])
    resp = session.get(OPEN_METEO, params={"name": name, "count": 10, "language": "en"}, timeout=20)
    resp.raise_for_status()
    best, n, spread = choose(resp.json().get("results") or [], iso, region)
    row = {**venue, "country_code": iso, "n_candidates": n, "spread_km": round(spread, 1)}
    if best is None:
        return {**row, "latitude": "", "longitude": "", "matched": "", "admin1": "", "population": "",
                "status": "NO_MATCH"}
    return {**row, "latitude": best["latitude"], "longitude": best["longitude"], "matched": best.get("name"),
            "admin1": best.get("admin1") or "", "population": best.get("population") or "",
            "status": status(best, n, spread)}


FIELDS = ["team_id", "team", "competition", "venue", "city", "country_code", "latitude", "longitude", "matched",
          "admin1", "population", "n_candidates", "spread_km", "status"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", help="write the proposal CSV here (dry run)")
    ap.add_argument("--from-csv", help="load a reviewed proposal instead of geocoding")
    ap.add_argument("--execute", action="store_true", help="insert the proposal's OK rows for teams with no venue yet")
    args = ap.parse_args()

    if args.from_csv:
        rows = list(csv.DictReader(open(args.from_csv)))
    else:
        conn = psycopg2.connect(DSN)
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            cur.execute(HOME_VENUE_SQL, (list(DOMESTIC),))
            venues = home_venues(cur.fetchall())
        conn.close()
        session, rows = requests.Session(), []
        for v in sorted(venues.values(), key=lambda x: x["team"]):
            rows.append({k: geocode(session, v).get(k, "") for k in FIELDS})
            time.sleep(0.25)
        if args.out:
            with open(args.out, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=FIELDS)
                w.writeheader()
                w.writerows(rows)
    bad = [r for r in rows if r["status"] not in ("OK", "REVIEWED_OK")]
    print(f"{len(rows)} teams without a venue row; OK {len(rows) - len(bad)}, needs a look {len(bad)}")
    for r in bad:
        print(f"  {r['status']:9s} {r['team']} | {r['venue']} | {r['city']} | cands {r['n_candidates']} "
              f"spread {r['spread_km']} km")
    if not args.execute:
        print("DRY RUN: nothing written.")
        return
    conn = psycopg2.connect(DSN)
    done = 0
    with conn.cursor() as cur:
        for r in rows:
            if r["status"] not in ("OK", "REVIEWED_OK"):
                continue
            cur.execute("""INSERT INTO futbol.team_venues (team_id, venue_name, city, country, latitude, longitude)
                           VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (team_id) DO NOTHING""",
                        (int(r["team_id"]), r["venue"], r["city"], COUNTRY_NAME[r["country_code"]],
                         float(r["latitude"]), float(r["longitude"])))
            done += cur.rowcount
    conn.commit()
    conn.close()
    print(f"inserted {done} rows (existing rows are never overwritten)")


if __name__ == "__main__":
    main()
