# Futbol Modelo — Data-Source & Licensing Register

**Status:** Draft — inventory compiled from the actual ingestion code
and its header comments (`src/ingestion/*.py`) as of 2026-09-26, not
guessed. Flagged gaps below need a real terms-of-service read before
this register can be called complete — see "Open gaps." Understat's
terms were checked on 2026-10-16 (gap 1a); the other gaps are unchanged.

## Status update, 2026-11-08 (added; the text above and below keeps its original dates)

This register is **still not a clearance**: nothing below says any FBref or Understat record is licensed for the way it
is used. What changed since the draft above:

- **Owner resolutions.** FBref (2026-10-26): no further automated FBref loads without permission; inventory sourced records
  and dependencies, seek written permission if useful, prioritize permitted replacement, preserve existing records pending
  review. Understat (2026-10-26, 2026-10-29, 2026-11-05): ADR-019 stays (no new Understat leagues); preserve existing records
  and prediction history; freeze new Understat-dependent promotions; progressively and versionedly replace historical
  Understat data by league/season/market with permitted sources, with a validated goals-only fallback where no permitted xG
  exists; no outreach to Understat now, no deletion, no risk acceptance.
- **Automation (verified 2026-11-08).** No production CronJob references Understat, FBref or soccerdata. Their loaders
  (`load_fbref`, Understat shots, `run_historical_fbref_backfill.sh`) remain in the repository as manual tools only.
- **Lineage and dependencies.** What is stored from each source, which models and live outputs depend on it, and the
  prediction history that carries it are in `docs/DATA_SOURCE_DEPENDENCIES_2026-11-08.md`. The most consequential
  finding: the live in-play remaining-goals curve and the red-card factors are constants derived from Understat goal
  minutes and shots, and the API-Football xG scale factors (1.108, 1.095) were derived by comparison with Understat.
- **API-Football rows.** On 2026-11-08 API-Football goalkeeper saves and goals conceded were written into FBref-origin
  EPL player rows (2021-22, 2022-23, 2025-26), so those rows now have mixed provenance.
- **Unchanged.** Gaps 1a and 1b below, and every other open gap, are as they were.

## Inventory

| Source | Used for | Access | Update frequency | Attribution required? | Redistribution/commercial-use notes |
|---|---|---|---|---|---|
| **Understat** | Soccer match results + shot-level xG/player stats (EPL/Serie A/La Liga history; Bundesliga 2021-22 to 2025-26 added 2026-10-14) | Scraped, no API key (`src/ingestion/loader.py`, `load_understat`). **`robots.txt` disallows all crawling** (checked 2026-10-16) | One-off historical backfill per league; the nightly refresh does not pull it, 2026-27 xG comes from API-Football | None stated on the site | **No terms or licence published; `robots.txt` is `Disallow: /`. Treat as unlicensed** — see gap 1a |
| **FBref** | Soccer match/player stats, World Cup knockout data (`load_fbref`); EPL 2021-23 and 2025-26 player rows, World Cup 2026 matches | Scraped via `soccerdata`, no API key | Manual/historical loads; not called by the nightly CronJobs | Not stated on the terms page read | **Terms prohibit automated access without written permission** (checked 2026-10-16) — see gap 1b |
| **API-Football** | Corners, cards, saves, shots-on-target, possession (soccer); live odds (`match_odds_history`) via `odds` mode | Paid API, key required (`src/ingestion/api_football.py`) | Ongoing (intraday odds, daily/nightly stats) | Per API-Football's own ToS — **not re-read for this register, see below** | Paid-tier commercial terms apply; ADR-004 already documents the operational risk of depending on this being the *primary* MLS data path with no free fallback |
| **nflverse** (via `nfl_data_py`) | NFL schedule, scores, real closing market lines, player box scores | Free, no API key, no rate limit — stated directly in the ingestion header (`src/ingestion/nfl_data.py`) | Season backfill + weekly | **Yes — CC-BY, per the code's own header comment** | CC-BY permits reuse with attribution; this project should carry that attribution publicly (see "Open gaps") |
| **nba_api** (wraps stats.nba.com) | NBA schedule, results, player box scores | Free, no API key (`src/ingestion/nba_data.py`) | Season backfill + ongoing | Not confirmed — **gap, see below**. `nba_api` is a third-party wrapper around an undocumented-for-third-party-use NBA.com endpoint, not an official NBA data product | Not confirmed — **gap, see below**; no official commercial-use grant is known to exist for this endpoint |
| **StatsBomb open data** | Researched for MLS custom xG (not currently ingested — see the deferred "Phase 4: MLS custom xG" ticket) | Free, public GitHub release (2023 MLS season only, static) | One-time historical, not a live feed | **Yes — "Data provided by StatsBomb" attribution required**, per the deferred ticket's own research notes | Free for non-commercial/research use per StatsBomb's stated terms; **the live public site is arguably a commercial-adjacent use** — worth a real terms re-read before this data is ever wired in, not just before its non-commercial research use |

## Coverage gaps (by design, not oversight)

- **Player props (`PLAYER_GOALS`, `PLAYER_SAVES`):** soccer-only,
  MLS-only today — the only league with `player_match_stats`
  populated (La Liga's historical FBref backfill was deliberately
  skipped; EPL/Serie A shipped 2026-09-21). See
  `docs/RESEARCH_PROTOCOL.md` for how new markets get validated before
  shipping.
- **NFL/NBA player props:** no real market line exists for individual
  player props from either free source used here — both self-generate
  candidate lines around a prediction rather than pricing against a
  real book, stated explicitly in `README.md` and `CLAIMS.md`.
- **World Cup knockout:** FBref-sourced, historical only, feeds
  `knockout_extension()` in `src/models/dixon_coles.py`.

## Rate limits (as coded, not necessarily as published)

- **API-Football:** paid-tier rate limits apply; ADR-004 documents the
  real operational cost of MLS depending on this tier being active
  with no coded fallback.
- **nflverse/nba_api:** no rate limit encountered or coded around, per
  the ingestion headers — but "no rate limit observed" is not the same
  claim as "no rate limit exists," see gaps below.

## Open gaps — need a real ToS/attribution read, not assumed

This register is only as honest as `CLAIMS.md`'s own three-tier
standard demands, so these are stated as gaps rather than papered
over:

1. **Understat and FBref scraping terms** were never confirmed against
   either site's actual terms of service in this session — the code
   comments describe *how* data is fetched, not *under what license*.
   Both are widely scraped by the public soccer-analytics community,
   but "commonly done" is not the same as "confirmed permitted,"
   especially for a site that publishes derived predictions publicly.
   Split on 2026-10-16:

   **1a. Understat — checked, answer is "no permission exists."**
   Fetched directly on 2026-10-16 01:25 UTC (not from a summary):
   - `https://understat.com/robots.txt` (HTTP 200, last modified
     2020-07-13) is exactly `User-agent: *` / `Disallow: /`. It asks
     every crawler to stay out of every path, including the match pages
     the project scrapes.
   - No terms of service, terms of use, privacy or legal page exists:
     `/terms`, `/privacy`, `/legal`, `/tos` and `/about` all return 404.
     The home page footer has only "© understat 2017—2026" and
     `support@understat.com`; there is no statement of data ownership,
     licence or attribution.
   - `/api` returns HTTP 200 with a JSON error message in Russian
     ("method name or parameters not received"): the site's own
     back-end endpoint, not published API documentation.
   - A web search found no Understat terms; the only hits were
     third-party scraping libraries (`understatapi`, `ScraperFC`) that
     disclaim any affiliation.

   What this does and does not mean: there is no licence to scrape or
   to republish derived data, and the only machine-readable policy is a
   blanket disallow that the project's scraping (`soccerdata`) does not
   honour. It is not a terms-of-service prohibition, because there are
   no terms to read; it is also not a grant. The register therefore
   cannot call Understat use "permitted." Legal exposure has not been
   assessed and this is not legal advice.

   **Decision (2026-10-15):** no new Understat leagues. EPL, Serie A,
   La Liga and the Bundesliga (history loaded 2026-10-14) are the last.
   Ligue 1 was planned on the Understat route and is marked `[SCOPED]`
   in Todoist until an alternative for pre-2023 xG is chosen; API-Football
   xG covers 2023-24 onwards. **Still open for the owner:** whether to
   keep relying on the Understat data already loaded for the four
   leagues. Options on the table: ask `support@understat.com` for
   permission; accept the risk knowingly and record it here; replace the
   history with a freely licensed source if one exists (researched
   2026-10-15: none found for 2021-23 xG in the priority leagues, see
   `docs/DATA_ALTERNATIVES_XG_2026-10.md` and ADR-018/ADR-019); or move to a
   licensed provider.

   **1b. FBref (Sports Reference) — checked 2026-10-16: the terms prohibit
   what the project does.** Source: `https://www.sports-reference.com/data_use.html`
   (page footer "Site Last Updated: Wednesday, October 14", no year), read
   through the fetch tool's summariser, so quotes are short fragments and the
   full page should be re-read by a person before relying on them. Relevant
   wording: the terms bar users from using "any automated means to access or
   use the Site", including "scripts, bots, scrapers, data miners, or similar
   software", "without our express written permission"; they ask "Please do not
   attempt to aggressively spider data from our web sites"; they say "you should
   not create websites or tools based on data you scrape from Sports Reference";
   they bar copying data into any store that "competes with or constitutes a
   material substitute"; and they bar using the data to train AI models without
   permission. No numeric rate limit is stated on that page (it points to a
   separate bot-traffic page, not read). The page says users "are free to reuse
   facts found on this site in accordance with copyright laws" and states no
   attribution requirement. The research agent could not load `fbref.com`
   itself (403), so whether FBref still publishes xG / Opta stats is not
   verified; only the Sports Reference terms were read.

   What this means for the project: `src/ingestion/loader.py` scrapes FBref
   through `soccerdata` (`load_fbref`, used for EPL/Serie A/La Liga history and
   for the World Cup 2026 rows with `external_ref` `fbref-wc:`). The nightly
   CronJobs in `k8s/cronjobs.yaml` do not call it (no `fbref` there); it is a
   manual/historical load, and the EPL 2021-22, 2022-23 and 2025-26 player rows
   and the World Cup matches came from it. As with Understat there is no
   licence to scrape; here there is an explicit written prohibition. The
   exposure is the data already loaded and any future FBref load. Legal
   exposure unassessed; not legal advice. Owner decision needed (Todoist, same
   family as gap 1a): stop FBref loads, ask Sports Reference for written
   permission, or accept and record the risk.
2. **nba_api / stats.nba.com terms** — same gap. `nba_api` is a
   well-known open-source wrapper, but the underlying endpoint has no
   published third-party data license; the project has not stated
   anywhere it accepted a specific risk here.
3. ~~**nflverse attribution is not yet visible on the live site**~~ —
   **Fixed 2026-09-29**: added a "Data sources & attribution" section
   to `README.md`. (Still not on the live site's own footer/about
   page, just the repo's README — a smaller remaining gap than before,
   worth closing fully if/when the site gets an About page.)
4. **API-Football's redistribution terms** for derived predictions
   (as opposed to raw data) were not re-read for this register.

None of these gaps block current operation — they're flagged because
"document the data-source register" was the actual ask, and an honest
register says where it doesn't yet have an answer rather than filling
the cell with a guess.

## Related documents

- `docs/DATA_ALTERNATIVES_XG_2026-10.md` — free alternatives to Understat
  for shot-level data and xG: what exists, under what terms, and what is
  not verified.

- `docs/RESEARCH_CHARTER.md`, `docs/RESEARCH_PROTOCOL.md` — this
  register is what those documents' data-availability claims rest on.
- ADR-004 in `docs/DECISIONS.md` — the API-Football dependency risk.
