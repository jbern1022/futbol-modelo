"""Pure parts of scripts/geocode_team_venues.py: home-venue choice, candidate choice, aliases, status flags."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from geocode_team_venues import (  # noqa: E402
    MIN_POPULATION, city_and_region, choose, country_code, haversine_km, home_venues, status,
)

D1, D2 = datetime(2025, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_most_frequent_home_venue_wins_and_ties_go_to_the_most_recent():
    rows = [(1, "A", "Premier League", "Old Ground", "Town", 10, D1),
            (1, "A", "Premier League", "New Ground", "Town", 40, D2),
            (2, "B", "Serie A", "X", "C", 5, D1), (2, "B", "Serie A", "Y", "C", 5, D2)]
    best = home_venues(rows)
    assert best[1]["venue"] == "New Ground" and best[2]["venue"] == "Y"


def _r(name, cc, lat, lon, pop, admin1=""):
    return {"name": name, "country_code": cc, "latitude": lat, "longitude": lon, "population": pop, "admin1": admin1}


def test_country_is_filtered_client_side_and_the_most_populous_place_in_it_wins():
    res = [_r("Chester", "GB", 53.19, -2.89, 80000), _r("Chester", "US", 39.85, -75.36, 34000, "Pennsylvania"),
           _r("Chester", "US", 36.0, -85.0, 9000, "Tennessee")]
    best, n, spread = choose(res, "US", None)
    assert best["admin1"] == "Pennsylvania" and n == 2 and spread > 100


def test_region_narrows_the_candidates_when_it_matches():
    res = [_r("Columbus", "US", 39.96, -83.0, 900000, "Ohio"), _r("Columbus", "US", 32.46, -84.99, 200000, "Georgia")]
    assert choose(res, "US", "Georgia")[0]["admin1"] == "Georgia"
    assert choose(res, "US", "Nowhere")[0]["admin1"] == "Ohio"       # an unmatched region does not empty the list


def test_no_candidate_in_the_country_is_no_match():
    assert choose([_r("Rome", "US", 43.2, -75.4, 33000)], "IT", None)[0] is None


def test_aliases_fix_native_spellings_and_regions_are_split_off():
    assert city_and_region("Roma") == ("Rome", None) and city_and_region("La Coruna")[0] == "A Coruña"
    assert city_and_region("Seattle, Washington") == ("Seattle", "Washington")


def test_canadian_mls_cities_get_the_canadian_country_code():
    assert country_code("Major League Soccer", "Montreal, Quebec") == "CA"
    assert country_code("Major League Soccer", "Seattle, Washington") == "US"
    assert country_code("Premier League", "Leeds") == "GB"


def test_status_flags_small_places_before_ambiguity():
    big, small = {"population": 500_000}, {"population": MIN_POPULATION - 1}
    assert status(big, 1, 0.0) == "OK" and status(big, 3, 10.0) == "OK"
    assert status(big, 3, 400.0) == "AMBIGUOUS" and status(small, 3, 400.0) == "LOW_POPULATION"
    assert status({}, 1, 0.0) == "LOW_POPULATION"


def test_haversine_known_distance():
    assert abs(haversine_km(51.5074, -0.1278, 48.8566, 2.3522) - 343.5) < 3      # London to Paris


def test_country_is_stored_as_a_name_like_the_existing_mls_rows_not_an_iso_code():
    from geocode_team_venues import COUNTRY_NAME
    assert COUNTRY_NAME["US"] == "USA" and COUNTRY_NAME["CA"] == "Canada" and COUNTRY_NAME["GB"] == "England"
    assert set(COUNTRY_NAME) >= {"GB", "IT", "ES", "DE", "US", "CA"}
