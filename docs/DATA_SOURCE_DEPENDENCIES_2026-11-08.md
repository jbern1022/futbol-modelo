# FBref and Understat: what depends on them (inventory, 2026-11-08)

For Todoist `6hmV7JJxQpG2Wqhf` (Understat) and `6hmVCJQVqgwHfP67` (FBref). **Read-only**: database SELECTs, `kubectl get`, and code search. Nothing was
changed, deleted, loaded or requested from either provider. This inventory says what exists and what depends on it; it
does **not** say the data is cleared for use. Rights for both remain unresolved (`docs/DATA_LICENSING.md`, owner
resolutions 2026-10-26 and 2026-11-05: preserve existing records, no new automated loads, replace progressively with
permitted sources, no deletion).

## 1. Is anything still loading from them automatically? No.

- None of the 9 production CronJobs references Understat, FBref or soccerdata. The nightly refresh runs
  `ingestion.api_football` (MLS, EPL, SERIE_A, LA_LIGA), `ingestion.nfl_data`, `ingestion.nba_data`,
  `rebuild_features.py` and `compute_team_ratings.py`.
- Manual-only loaders remain in the repo: `src/ingestion/loader.py` (`load_fbref`, shots via Understat),
  `scripts/backfill_understat_shots.py`, `scripts/run_historical_fbref_backfill.sh`. They do nothing unless someone runs them.
- `k8s/pvc-soccerdata-cache.yaml` defines a cache volume for soccerdata; no running pod mounts it.
- 2026-27 team xG comes from API-Football (`team_match_stats.xg`, rescaled; see section 4), not Understat.

## 2. What is stored, by source

| Where | Source | Content |
|---|---|---|
| `matches.external_ref` prefix `understat:` | Understat (loader created the match) | EPL 1,900 (2021-22 to 2025-26), SERIE_A 1,900, LA_LIGA 380 (2025-26) |
| `matches.understat_game_id` | Understat id mapped onto API-created matches | BUNDESLIGA 1,530 (2021-22 to 2025-26), LA_LIGA 1,520 (2021-22 to 2024-25); also all EPL/SERIE_A above |
| `matches.external_ref` prefix `fbref-wc:` | FBref | 96 World Cup 2026 matches (since reconciled to API-Football scores, 104/104 final) |
| `team_match_stats_by_source` source `understat` | Understat | 6,100 team-match rows with xG: BUNDESLIGA 5 seasons x 612, LA_LIGA 4 seasons x 760 |
| `team_match_stats_by_source` source `fbref` | FBref | 3,040 rows, EPL 2021-22, 2022-23, 2023-24, 2025-26 (760 each), **no xG** |
| `team_match_stats.xg` (live, used by models) | Understat for 2021-22 to 2025-26; API-Football (x1.108, BUNDESLIGA x1.095) for 2026-27 | 100% coverage in EPL, SERIE_A, LA_LIGA, BUNDESLIGA every season. No per-row source column; source is inferred from season and the two tables above |
| `shots` | Understat | 183,839 shots (BUNDESLIGA 40,335; EPL 49,340; LA_LIGA 46,218; SERIE_A 47,946), 2021-22 to 2025-26, each with `source_xg`. `shots_archive` is empty |
| `players.fbref_id` | FBref | 1,038 players (910 with no API-Football id) |
| `players.understat_id` | Understat | 3,801 players (2,567 with no API-Football id) |
| `player_match_stats` rows whose player has an FBref id and no API id | FBref | EPL 2021-22: 10,100; 2022-23: 10,811; 2025-26: 8,219 |
| `teams.fbref_id`, `teams.understat_id` | n/a | 0 of 252 teams (name maps in `src/ingestion/entities.py` are used instead) |

**Mixed provenance created on 2026-11-08:** the goalkeeper-saves backfill wrote API-Football goals conceded into 2,295
and saves into 2,113 goalkeeper rows of those FBref-origin EPL seasons (2021-22, 2022-23, 2025-26). Those rows are now partly
FBref (identity, minutes, shots) and partly API-Football (saves, goals conceded). The saves are the permitted part; the
rest of each row is unchanged.

## 3. Models, features and outputs that use them

| Dependency | Source data | Where it reaches users |
|---|---|---|
| **Goals + xG blend** (`models/xg_blend.py`, ADR-016/018) | `team_match_stats.xg` 2021-22 to 2025-26 (Understat) plus 2026-27 API xG scaled to Understat | 1X2, TOTAL_GOALS, BTTS for EPL, SERIE_A, LA_LIGA, BUNDESLIGA. 3,397 predictions from the current blend model versions (since 2026-10-07) |
| **Props features** `xg_for_r5`, `xg_against_r5` | rolling `team_match_features` over `team_match_stats.xg` | CORNERS, SOT, CARDS in the four xG leagues (about 4,270 predictions across model versions). MLS has no xG and is not trained on |
| **Player props features** (`p_xg_r5`, `p_shots_r5`, ... in `models/props.py`) | `player_match_stats` | PLAYER_GOALS, PLAYER_SAVES. The EPL rows for three seasons are FBref-identity rows (section 2). Origin of `player_match_stats.xg` per row not traced |
| **API xG scale factors** 1.108 / 1.095 (`ingestion/api_football.py`) | derived by comparing API xG with **Understat** xG | every 2026-27 xG value: the live current-season xG is only on the right scale because of an Understat comparison |
| **In-play remaining-goals curve** (`predictions/live_winprob.py`, ADR-013) | 10,160 EPL + SERIE_A goal minutes from Understat shots | live win probability for every league, polled every minute (`futbol-live-winprob`) |
| **Red-card factors** (`RED_CARD_FACTORS`, `experiment_redcard_calibration*.py`) | `shots` goal minutes (EPL, SERIE_A, LA_LIGA); BUNDESLIGA from API events; MLS from API events | live win probability after a red card |
| **Custom xG model** (`scripts/train_xg_model.py`, `/custom-xg` page) | `shots.source_xg` as the benchmark | a published explainer page; trained and compared against Understat's own xG |
| **Source reconciliation view** (`v_source_reconciliation`, `report_source_reconciliation.py`) | FBref corners and shots on target vs API-Football | internal quality check only |

The constants in the two in-play rows are **derived outputs hard-coded into the code**: replacing the underlying data
does not remove them. They would have to be re-derived from permitted data (API-Football `fixtures/events` carries goal
minutes) and re-validated.

## 4. Prediction history that carries this lineage

Immutable and to be preserved. Counts as of 2026-11-08: blend-model predictions 3,397 (BUNDESLIGA 198, EPL 1,000, LA_LIGA 999,
SERIE_A 1,200); props predictions from models trained with xG features: CARDS 442, CORNERS 1,994, SOT 1,832. The
`model_versions` rows record `xg_blend_weight`, and since 2026-11-08 the code records `rating_model` and xG coverage
(branch `feat/dixon-coles-snapshots`), so future lineage is explicit; the history before that is inferred from params.

## 5. What could replace Understat, by league and season (coverage facts, not a decision)

From the 2026-10-14 findings (spot checks of 3 matches per season, so indicative, not a coverage rate): API-Football
`expected_goals` was clean from 2023-24 for the Bundesliga, Ligue 1 and Eredivisie, partial in 2022-23 (2 of 3 for
the first two, 0 of 3 for the Eredivisie) and absent in 2021-22. **For EPL, SERIE_A and LA_LIGA the earlier-season
coverage was not checked here**; the 1.108 scale was measured on matches that have both sources (registry
2026-10-03). If those leagues behave like the Bundesliga, a permitted-source xG history would cover **2023-24
onward** and **2021-22 and 2022-23 would have none**; for those seasons the Round 6 rule applies (separately
validated, versioned goals-only fallback, `models.xg_blend.rating_model_choice`). API xG is on a different scale
from Understat (x1.108), and each replacement changes the model, so it needs the registry-first validation and
the owner's go-ahead. See also `docs/DATA_ALTERNATIVES_XG_2026-10.md`.
For the in-play constants, API-Football `fixtures/events` carries goal minutes (already used for the MLS and Bundesliga red-card
factors); its coverage for the older European seasons was not checked here.

## 6. Unknowns (not verified here)

- The rights position of any of this data, and whether any replacement source's terms permit this use.
- Per-row source of `team_match_stats.xg` for EPL and SERIE_A (no `by_source` rows; inferred from match origin).
- Per-row source of `player_match_stats.xg`, key passes and other player fields.
- Whether FBref still publishes the fields loaded (fbref.com returned 403 to the tools used earlier).
- (Resolved 2026-11-08.) The four extra LA_LIGA 2025-26 matches (384 vs 380) are API-Football-created copies of matches the
  Understat loader had already created; they carry `status = 'duplicate'` (Athletic-Osasuna, Mallorca-Valencia, Barcelona-Betis,
  Valencia-Oviedo). Every feature builder filters on `status = 'final'`, so they have no feature rows and no predictions; they
  leave 8 team-stats and 126 player-stats rows that nothing reads.
- Downstream use outside this repository (published copies, the GitHub mirror, cached pages).

## 7. Method

Section 2 and 4 numbers: SELECTs on 2026-11-08 against `matches`, `team_match_stats`, `team_match_stats_by_source`,
`shots`, `players`, `player_match_stats`, `predictions`, `model_versions` (read-only session). Section 1: `kubectl get cronjob -o json`
and `kubectl get pvc/pods`. Section 3: code search for `understat|fbref|futbol.shots|xg` under `src`, `scripts`, `api`, `k8s`.
