-- Shadow (challenger) predictions, kept in their OWN tables (Todoist 6hqqP99w59C6F7vf, ADR-021).
-- A separate table, not a flag on futbol.predictions, so that no existing reader (v_graded_predictions, the
-- scorecard, calibration, bankroll, the API, the daily digest, ...) can ever see a challenger: "no shadow
-- influence on production" is then structural, not a filter every query must remember.
-- Same discipline as the ledger: append-only, locked before kickoff, graded once and never changed.
-- A shadow row is only accepted for a model version REGISTERED as a challenger for that league and market
-- and not since retired or promoted (futbol.v_cohort_shadows, migration 0046). Nothing writes here yet.
CREATE TABLE IF NOT EXISTS futbol.shadow_predictions (
    shadow_prediction_id BIGSERIAL PRIMARY KEY,
    match_id             INT NOT NULL REFERENCES futbol.matches(match_id),
    model_version_id     INT NOT NULL REFERENCES futbol.model_versions(model_version_id),
    market               TEXT NOT NULL,
    subject_team_id      INT REFERENCES futbol.teams(team_id),
    subject_player_id    INT REFERENCES futbol.players(player_id),
    side                 TEXT,
    line                 NUMERIC(6,2),
    probability          NUMERIC(6,5) NOT NULL CHECK (probability > 0 AND probability < 1),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    context              JSONB
);
CREATE UNIQUE INDEX IF NOT EXISTS shadow_predictions_natural_key ON futbol.shadow_predictions
    (match_id, model_version_id, market, COALESCE(subject_team_id, '-1'::integer),
     COALESCE(subject_player_id, '-1'::integer), COALESCE(side, ''::text), COALESCE(line, '-9999'::integer::numeric));
CREATE INDEX IF NOT EXISTS idx_shadow_predictions_version ON futbol.shadow_predictions (model_version_id);

CREATE TABLE IF NOT EXISTS futbol.shadow_prediction_grades (
    shadow_prediction_id BIGINT PRIMARY KEY REFERENCES futbol.shadow_predictions(shadow_prediction_id),
    outcome              TEXT NOT NULL CHECK (outcome IN ('hit', 'miss', 'void')),
    actual_value         NUMERIC(8,3),
    graded_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    grader_version       TEXT NOT NULL,
    void_reason          TEXT,
    CONSTRAINT shadow_grades_void_reason_only_when_void CHECK (void_reason IS NULL OR outcome = 'void')
);

CREATE OR REPLACE FUNCTION futbol.forbid_shadow_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'shadow predictions and grades are immutable (ledger integrity)';
END $$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION futbol.check_shadow_prediction() RETURNS trigger
SET search_path TO futbol, pg_temp AS $$
DECLARE ko TIMESTAMPTZ; lg TEXT;
BEGIN
    SELECT m.kickoff_utc, l.code INTO ko, lg
    FROM matches m JOIN seasons s USING (season_id) JOIN leagues l USING (league_id)
    WHERE m.match_id = NEW.match_id;
    IF NEW.locked_at >= ko THEN
        RAISE EXCEPTION 'shadow prediction locked after kickoff (% >= %)', NEW.locked_at, ko;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM v_cohort_shadows c
                   WHERE c.league = lg AND c.market = NEW.market AND c.model_version_id = NEW.model_version_id) THEN
        RAISE EXCEPTION 'model version % is not a registered challenger for % / %', NEW.model_version_id, lg, NEW.market;
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_shadow_predictions_no_update ON futbol.shadow_predictions;
CREATE TRIGGER trg_shadow_predictions_no_update BEFORE UPDATE OR DELETE ON futbol.shadow_predictions
    FOR EACH ROW EXECUTE FUNCTION futbol.forbid_shadow_mutation();
DROP TRIGGER IF EXISTS trg_shadow_predictions_rules ON futbol.shadow_predictions;
CREATE TRIGGER trg_shadow_predictions_rules BEFORE INSERT ON futbol.shadow_predictions
    FOR EACH ROW EXECUTE FUNCTION futbol.check_shadow_prediction();
DROP TRIGGER IF EXISTS trg_shadow_grades_no_update ON futbol.shadow_prediction_grades;
CREATE TRIGGER trg_shadow_grades_no_update BEFORE UPDATE OR DELETE ON futbol.shadow_prediction_grades
    FOR EACH ROW EXECUTE FUNCTION futbol.forbid_shadow_mutation();
