-- team_fixtures: record the opponent and the fixture's venue (Todoist 6hf57M7W6CgXjH77, 6hf54j2hMP87xjR7).
-- Without them the distance a team travelled for an away game cannot be computed (a cup or continental opponent
-- is often not a tracked team, and the table stored only is_home). All columns are nullable: existing rows stay
-- NULL until backfill_team_fixtures.py is re-run for their league and season, and a missing value means "not
-- fetched", never "no opponent". Coordinates are NOT stored here: API-Football venues carry none; they come from
-- futbol.team_venues or a geocoder, joined at feature time.
ALTER TABLE futbol.team_fixtures
    ADD COLUMN IF NOT EXISTS opponent_api_team_id INT,
    ADD COLUMN IF NOT EXISTS opponent_name        TEXT,
    ADD COLUMN IF NOT EXISTS api_venue_id         INT,
    ADD COLUMN IF NOT EXISTS venue_name           TEXT,
    ADD COLUMN IF NOT EXISTS venue_city           TEXT;
