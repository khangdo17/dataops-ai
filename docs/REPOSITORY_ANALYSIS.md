# Repository Analysis (Phase 0)

Read-only inspection of the two upstream pipelines and the portfolio frontend
that DataOps AI must integrate with, without adding any runtime coupling.
Every claim below is either **VERIFIED** (read directly from the named file)
or marked **ASSUMPTION** / **UNVERIFIED** / **NOT FOUND IN REPO**. No code was
executed, no database was accessed, no credentials were read beyond variable
names.

Repos inspected (all at commit state on disk, 2026-12-20):

1. `air-quality-monitoring-platform-main` (public, standalone GitHub repo)
2. `vietnam-market-pulse-main` (public, standalone GitHub repo)
3. `khangdo-portfolio-main` (private Next.js portfolio/dashboard frontend)

---

## 1. Air Quality Monitoring Platform

### Purpose
District-level (18 Ho Chi Minh City districts) air quality + weather
ingestion feeding a public dashboard at `khangdo.dev/air-quality`.
**VERIFIED** — `README.md`.

### Stack
- Python 3.11, single dependency `requests>=2.32,<3` — **VERIFIED**,
  `requirements.txt`.
- GitHub Actions for orchestration — **VERIFIED**,
  `.github/workflows/update-air-quality.yml`.
- Supabase (PostgreSQL + REST API, written to via raw HTTP, not the
  `supabase-py` SDK) — **VERIFIED**, `scripts/fetch_air_quality_weather.py`
  class `SupabaseRestClient` (lines 505–549), using
  `POST/PATCH {SUPABASE_URL}/rest/v1/{table}` with
  `Prefer: resolution=merge-duplicates,return=minimal` for upserts.
- Data sources: Open-Meteo Air Quality (CAMS global, no key), Open-Meteo
  Forecast (weather, no key), Google Air Quality API `history:lookup`
  (optional, currently disabled by default) — **VERIFIED**, README +
  script constants.

### Scheduling / trigger mechanism
- `cron: "7 * * * *"` (hourly, minute 7) + `workflow_dispatch` (manual) —
  **VERIFIED**, `.github/workflows/update-air-quality.yml` lines 4–10.
- `concurrency: group: air-quality-ingestion, cancel-in-progress: false` —
  overlapping runs are queued, not cancelled — **VERIFIED**, same file,
  lines 12–14.
- `timeout-minutes: 15` per job — **VERIFIED**, same file line 19.
- Google's own sub-schedule is **inside the Python script**, not the cron:
  it only calls Google on even hours (`now.hour % 2 == 0`), independent of
  the GitHub Actions cron firing exactly on the hour — **VERIFIED**,
  `fetch_air_quality_weather.py` `google_air_quality_state()` (lines
  978–1003).
- GitHub Actions cron is explicitly documented as best-effort/non-guaranteed
  timing; the pipeline compensates with a 4-hour Google lookback window
  (2x the 2-hour cadence) so a missed run is still covered by its
  neighbours — **VERIFIED**, script header comment lines 58–66 and README.

### DB schema for run-metadata table: `air_quality_pipeline_runs`
**VERIFIED** — full `CREATE TABLE` found in
`supabase/schema.sql` (lines 43–61), consolidated from
`supabase/migrations/20261111120000_add_hourly_history.sql` (adds the
per-source columns). Actual columns:

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity PK | |
| `run_id` | text | `uuid4()`, generated client-side, used to PATCH the row at run end |
| `status` | text | `'running'` → `'success'` \| `'partial_success'` \| `'failed'` |
| `rows_processed` | int, default 0 | count of `district_air_weather_latest` rows written |
| `rows_failed` | int, default 0 | count of per-district/per-stage failures |
| `error_message` | text | JSON-encoded failure list, or a single message on a hard crash |
| `air_quality_source` | text | `'google_aq'` \| `'open_meteo_cams'` \| `'mixed'` \| null — what the dashboard will actually display |
| `google_status` | text | `'disabled'` \| `'unconfigured'` \| `'scheduled'` \| `'skipped'` \| `'success'` \| `'partial_success'` \| `'failed'` |
| `google_api_calls` | int, default 0 | billing-relevant counter |
| `open_meteo_status` | text | `'success'` \| `'partial_success'` \| `'failed'` |
| `open_meteo_api_calls` | int, default 0 | |
| `air_quality_rows` | int, default 0 | rows written to `air_quality_hourly` this run |
| `weather_rows` | int, default 0 | rows written to `weather_hourly` this run |
| `started_at` | timestamptz, default now() | |
| `ended_at` | timestamptz | null while `status = 'running'` |

No source-availability boolean map exists on this table (unlike Market
Pulse's `pipeline_runs.sources`); per-source status is instead two separate
text/int column pairs (`google_status`/`google_api_calls`,
`open_meteo_status`/`open_meteo_api_calls`).

Related tables in the same schema (for context, not run-metadata):
`district_air_weather_latest` (one row/district snapshot),
`air_quality_hourly` (keyed `district, observed_at, source`),
`weather_hourly` (keyed `district, observed_at`) — **VERIFIED**,
`supabase/schema.sql`.

### Retry / failure handling
- HTTP retry: up to 4 attempts (`RETRY_BACKOFF_SECONDS = [2, 5, 10]`) on
  `{429, 500, 502, 503, 504}` plus timeouts/connection errors, with jittered
  backoff — **VERIFIED**, `request_json()` / `google_history_request()`,
  lines 251–285, 598–647.
- Non-retryable 4xx (other than 429) fail immediately, by design, "so a
  quota or key problem cannot multiply into a call storm" —
  **VERIFIED**, `docs/architecture.md` "Failure Handling" + code comment.
- Open-Meteo batch (6 districts/request) failures fall back to per-district
  requests — **VERIFIED**, `collect_open_meteo_payloads()` lines 903–946.
- Per-district, per-stage failures (`district`, `stage`, `error`) are
  accumulated in a `failures` list and written verbatim (JSON) to
  `air_quality_pipeline_runs.error_message`; run is marked
  `partial_success` rather than `failed` as long as at least one district
  succeeded — **VERIFIED**, `main()` lines 1037–1206.
- A district missing from Google falls back to CAMS for that hour; this is
  explicitly documented as "not an outage" — **VERIFIED**,
  `docs/architecture.md`.
- Secrets (`SUPABASE_SERVICE_ROLE_KEY`, `GOOGLE_MAPS_API_KEY`) are
  registered with a `scrub()` function and replaced with `***` in anything
  written to stderr or to the run-metadata table — **VERIFIED**, lines
  163–175.
- The run row is opened (`status='running'`) at the start of `main()` and
  always PATCHed at the end, in both the success and the outer `except`
  path — **VERIFIED**, lines 1024–1035, 1239–1279. If the process is
  killed (OOM, runner timeout) before the `except` block runs, the row can
  be left stuck at `status='running'` indefinitely — **ASSUMPTION** (not
  contradicted by any code; no watchdog/TTL mechanism was found in the
  repo).

### Data quality checks present
- Response-shape validation (`normalize_batch_response`: response count
  must match request count, every item must be an object) —
  **VERIFIED**, lines 288–307.
- Unit normalization: Google NO2/O3 (ppb) converted to µg/m³ at 25°C/1013.25
  hPa so a single column means one thing across sources — **VERIFIED**,
  `PPB_TO_UG_PER_M3`, lines 94–100, 650–664.
- Future-hour exclusion: `iter_past_hourly_rows` only keeps hours at or
  before the current hour, so `weather_hourly` never stores forecast rows
  — **VERIFIED**, lines 391–421.
- No explicit statistical anomaly detection, null-rate thresholds, or
  schema-drift checks beyond the above were found in the repo —
  **NOT FOUND IN REPO**.

### Freshness characteristics
- Nominal cadence: hourly (cron minute 7). Google sub-cadence: every 2
  hours when enabled (currently disabled in the shipped workflow —
  `GOOGLE_AQ_ENABLED: "false"` is hardcoded in the workflow env block) —
  **VERIFIED**, workflow file line 42.
- GitHub Actions cron is explicitly best-effort; a missed run is not
  retried by any mechanism inside this repo other than the 4-hour Google
  lookback window and the fact that Open-Meteo's own hourly payload
  already contains `past_days: 1` of history, so the *next* successful run
  naturally backfills any gap in `weather_hourly`/CAMS rows — **VERIFIED**,
  `fetch_batch_payloads()` params lines 556–590, and architecture.md
  "Failure Handling" (GitHub Actions schedules are best-effort...).
- No SLA, freshness alerting, or staleness check exists inside this repo —
  that is explicitly a gap DataOps AI is meant to fill
  (observability is **not** self-provided by the pipeline beyond the
  run-metadata table itself).

### Auth model
- Ingestion → Supabase: `service_role` key (full table access), read from
  GitHub Actions secrets (`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`) or a
  local `.env` — **VERIFIED**, `sample.env`, workflow file, `main()`.
- Dashboard → Supabase: anon/publishable key, RLS policies grant
  `anon` `SELECT`-only on all four tables, `service_role` full access —
  **VERIFIED**, `supabase/schema.sql` lines 133–207.
- No DataOps AI-specific credentials exist yet; DataOps AI would need its
  own **read-only** Supabase key (anon key is sufficient given the
  existing RLS, since `air_quality_pipeline_runs` already grants anon
  SELECT) — **ASSUMPTION** pending data-architect's confirmation of
  DataOps AI's own credential/connector model.

### Known integration limitations / edge cases (for DataOps AI as a
read-only metadata consumer)
- `run_id` is a client-generated UUID, not a DB sequence; `id` (bigint
  identity) is the only strictly monotonic/sortable key — **VERIFIED**.
- A run can be stuck at `status='running'` with `ended_at IS NULL`
  forever if the GitHub Actions job is killed abnormally (timeout, OOM,
  cancelled workflow) — **ASSUMPTION** (no cleanup job found in repo).
  DataOps AI's polling/incident logic must treat "running" rows older
  than the 15-minute job timeout as anomalous, not merely "in progress."
- `error_message` mixes two formats: a JSON array of
  `{district, stage, error}` objects (partial success) vs. a single plain
  string (hard crash in the outer `except`) — **VERIFIED**, lines 1194,
  1249. DataOps AI's parser must handle both shapes.
- No webhook/event emission exists; the only way to observe new runs is to
  poll `air_quality_pipeline_runs` (or subscribe to Supabase Realtime, which
  the portfolio frontend already does for `pipeline_runs` on the Market
  Pulse project — not currently done for this project's tables in the
  frontend, see §3) — **VERIFIED** (absence confirmed by reading the full
  script and workflow file).
- Two separate Supabase **projects** back the two pipelines (confirmed in
  §3); there is no cross-project join capability — DataOps AI must query
  each project independently and reconcile at the application layer.
- This repo and its Supabase schema are the **source of truth**; the
  portfolio repo explicitly documents "nothing here is applied from this
  repository" regarding schema (see §3) — DataOps AI must not assume the
  portfolio repo's `docs/pipeline/README.md` is 100% current; it is a
  best-effort contract description, not a migration source.

---

## 2. Vietnam Market Pulse Pipeline

### Purpose
Fetches crypto prices (CoinGecko), USD exchange rates
(ExchangeRate-API), and VN-Index (Entrade/DNSE) every 15 minutes into
Supabase, powering `khangdo.dev/pulse` — **VERIFIED**, `README.md`.

### Stack
- Python 3.11, `requests`, `supabase` (official Python SDK, not raw REST),
  `python-dotenv` — **VERIFIED**, `requirements.txt`,
  `pipeline/store.py` (`from supabase import create_client, Client`).
- GitHub Actions — **VERIFIED**,
  `.github/workflows/pipeline.yml`.
- Storage: Supabase (PostgreSQL + Realtime) — **VERIFIED**, README,
  `pipeline/store.py`.
- **No `supabase/` directory, no SQL/migration files exist in this repo** —
  **VERIFIED** (directory listing; confirmed absent). This is the single
  biggest gap versus the Air Quality repo: the schema of record for this
  pipeline cannot be read from source at all, only inferred from
  `pipeline/store.py`'s upsert/insert calls and from how the portfolio
  frontend queries the tables (see §3, which is itself only a best-effort
  description, not authoritative).

### Scheduling / trigger mechanism
- `cron: '*/15 * * * *'` (every 15 minutes) + `workflow_dispatch` —
  **VERIFIED**, `.github/workflows/pipeline.yml` lines 4–6.
- `timeout-minutes: 5` — **VERIFIED**, same file line 12.
- No `concurrency` group is declared (unlike the Air Quality workflow) —
  **VERIFIED** (absent from file). Overlapping runs beyond 5 minutes are
  possible in principle if GitHub Actions is slow to schedule, though at a
  15-minute cadence with a 5-minute timeout this is unlikely in practice —
  **ASSUMPTION**.

### DB schema for run-metadata table: `pipeline_runs`
**NOT FOUND IN REPO as SQL.** Inferred from code usage:

- Insert call: `get_client().table("pipeline_runs").insert(run).execute()`
  — **VERIFIED**, `pipeline/store.py` line 39 (`store_pipeline_run`),
  note this is an **insert**, not an upsert — every run keeps a row
  (append-only), unlike the other three Pulse tables which upsert in
  place.
- Fields inserted, from `pipeline/run.py` lines 88–96:

  | Field | Type (inferred) | Source |
  |---|---|---|
  | `run_at` | ISO8601 string (timestamptz) | `datetime.now(timezone.utc).isoformat()` at run start |
  | `status` | text | `'success'` (3/3 sources ok) \| `'partial'` (1–2 ok) \| `'failed'` (0 ok) |
  | `rows_written` | int | sum of rows upserted across crypto/exchange/vnindex |
  | `duration_ms` | int | wall-clock run duration |
  | `error_msg` | text or null | `"; ".join(errors)` from the three per-source try/excepts, or null |
  | `sources` | jsonb (object of 3 booleans) | `{"crypto": bool, "exchange": bool, "vnindex": bool}` |

- The portfolio frontend's own read query independently confirms this
  shape, adding only an inferred `id` (bigint, likely identity PK) —
  **VERIFIED** cross-reference,
  `khangdo-portfolio-main/src/app/api/pulse/data/fetchPulseData.ts` line
  32: `.select('id,run_at,status,rows_written,duration_ms,error_msg,sources')`.
- **No per-source error detail is stored** — `sources` is a flat boolean
  map (which of the 3 succeeded), and `error_msg` is a single concatenated
  string across all three jobs, not structured per-source error objects
  like Air Quality's `error_message` JSON array. This is a materially
  thinner schema than `air_quality_pipeline_runs`.
- No `started_at`/`ended_at` pair — only a single `run_at` timestamp
  (set at run **start**, before any fetch happens) plus a derived
  `duration_ms`. There is no persisted explicit end timestamp; `ended_at`
  would have to be computed as `run_at + duration_ms`.
- No `id` column was found declared anywhere (no SQL exists); its
  existence is inferred solely from the frontend `select('id,...')` query
  succeeding in production, which this analysis cannot verify (no DB
  access permitted) — **ASSUMPTION**.

### Retry / failure handling
- No HTTP retry/backoff logic at all in any of the three fetchers
  (`fetch_crypto.py`, `fetch_exchange.py`, `fetch_vnindex.py`) — each does
  a single `requests.get(..., timeout=15)` and raises on failure —
  **VERIFIED** (read all three files in full).
- Failure isolation is per-source via three independent `try/except`
  blocks in `run.py` (crypto, exchange, vnindex); one source failing does
  not block the others — **VERIFIED**, `pipeline/run.py` lines 36–81.
- `store_pipeline_run` itself is wrapped in a `try/except` that only
  prints a warning on failure — a failure to log the run is swallowed and
  does not fail the job — **VERIFIED**, lines 88–98.
- No scrubbing of secrets in error messages was found (the repo has no
  secrets embedded in fetch calls needing scrubbing, since all three
  external APIs are keyless; only Supabase credentials are sensitive and
  they are not echoed into `error_msg`) — **VERIFIED** by reading all
  fetch/store code.

### Data quality checks present
- None beyond `resp.raise_for_status()` and a single explicit check in
  `fetch_vnindex.py` (`if not closes: raise ValueError(...)`) —
  **VERIFIED**. No schema validation, no range/sanity checks, no
  duplicate-detection beyond the upsert `on_conflict` keys.

### Freshness characteristics
- Nominal cadence: 15 minutes. VN-Index source (Entrade/DNSE) only moves
  during HOSE trading hours (09:00–15:00 ICT, weekdays); off-hours runs
  will repeat the previous close — **VERIFIED** (documented in the
  portfolio repo's own proposal doc,
  `khangdo-portfolio-main/docs/proposals/pulse-market-history.md`, not in
  this pipeline repo itself — cross-repo corroboration, not a pipeline-repo
  source).
- `crypto_prices`, `exchange_rates`, `vn_indices` are all upserted in
  place (`on_conflict` keys: `coin_id`; `base,target`; `index_name`) —
  **VERIFIED**, README "Supabase tables" section + `store.py`. Only
  `pipeline_runs` retains history (append-only, confirmed above). This
  means DataOps AI has **no historical time series** to read for the three
  data tables themselves — only for run metadata.

### Auth model
- Ingestion → Supabase: `SUPABASE_SERVICE_KEY` (service role, bypasses
  RLS per README) read from GitHub Actions secrets or `.env.local` —
  **VERIFIED**, README "GitHub Actions secrets", `.env.example`,
  `pipeline/store.py`.
- Dashboard → Supabase: anon/publishable key
  (`NEXT_PUBLIC_SUPABASE_ANON_KEY`), confirmed from the portfolio repo —
  all four Pulse tables carry an anon SELECT policy per
  `khangdo-portfolio-main/src/app/api/pulse/data/route.ts` code comment
  — **VERIFIED** cross-repo, RLS policy SQL itself is **NOT FOUND IN
  REPO** (no migrations exist here either; the comment in the portfolio
  repo is the only evidence, treat as **UNVERIFIED** for exact policy
  definitions, though consistent behavior is corroborated by the frontend
  actually reading with only the anon key in production per its own
  code).

### Known integration limitations / edge cases
- **No schema source of truth exists in this repo at all** — any column
  DataOps AI relies on for `pipeline_runs`, `crypto_prices`,
  `exchange_rates`, or `vn_indices` is inferred from Python code and a
  secondary (frontend) consumer, not from an authoritative migration.
  This is a standing risk: a silent schema change in the live Supabase
  project would not be visible from source control.
- `error_msg` is unstructured (semicolon-joined free text across up to 3
  failures) — much harder to parse programmatically for root-cause
  analysis than Air Quality's JSON array.
- `pipeline_runs.sources` is a flat 3-key boolean map with no timestamps
  or error detail per source — DataOps AI cannot determine *why* a
  specific source failed from this table alone without also parsing
  `error_msg`'s free text (e.g., `"crypto: <exception message>"` by
  convention from `run.py` line 50, not a schema guarantee).
- No `run_id`/UUID correlator exists (unlike Air Quality's `run_id`); the
  only identifiers are `id` (assumed identity PK, unverified) and
  `run_at` (set at start, not unique if two runs somehow overlapped).
- Entrade/DNSE is an undocumented/unofficial public endpoint (code
  comment: "Same endpoint vnstock 0.2.9 uses internally") — higher risk of
  breaking changes outside the pipeline owner's control; no circuit
  breaker or source-health check exists beyond the bare `try/except`.
- Two independent Supabase projects (confirmed in §3): Air Quality and
  Market Pulse each have their own project, their own anon/service keys,
  and no cross-project relationship. DataOps AI must treat them as two
  separate connectors.

---

## 3. Portfolio / Dashboard Frontend (`khangdo-portfolio-main`)

### Purpose & stack
Personal portfolio + live dashboards at `/air-quality` and `/pulse`,
Next.js 16 / React 19 / TypeScript / Tailwind 4 — **VERIFIED**,
`package.json`.

### Existing dashboard UI patterns
- Each live feature is a client component (`'use client'`) with a
  dedicated data-loading hook under
  `src/components/<feature>/hooks/` (e.g. `useCrypto`, `useExchange`,
  `usePipelineHealth`, `useCryptoHistory`) — **VERIFIED**.
- Pattern per hook: `fetch()` an internal `/api/<feature>/data` route on
  mount for the initial payload, then open a Supabase Realtime channel
  (`getSupabase().channel(...).on('postgres_changes', ...)`) for live
  updates, merging rows into local React state — **VERIFIED**,
  `useCrypto.ts`, `usePipelineHealth.ts`.
- A `normalize*` module (e.g. `normalizeRun.ts`) defensively coerces raw
  Supabase row shapes into typed, null-safe interfaces before use —
  **VERIFIED**. This is a reusable pattern DataOps AI's own frontend
  (if any) should mirror for its own metadata rows.
- A degraded/sample-data fallback pattern exists for the Air Quality page:
  if the primary Supabase query throws, the page renders a clearly badged
  "Sample mode" snapshot (`buildSampleSnapshot()`) rather than erroring;
  secondary query failures (pipeline run row, hourly history) set a
  `degraded: true` flag with human-readable `degradedNotes` rather than
  blocking the page — **VERIFIED**, `src/app/air-quality/data.ts` lines
  114–136, 390–399. This graceful-degradation convention is directly
  relevant to DataOps AI's own incident/monitoring UI design.

### Data-fetching / API conventions
- Server-side aggregation: one internal Next.js Route Handler per
  dashboard (`GET /api/pulse/data`) does several parallel Supabase queries
  with `Promise.all` and returns one combined JSON payload plus a
  per-section `status: {cryptos, vnindex, rates, pipeline}` object of
  `'ok' | 'error'` — **VERIFIED**, `fetchPulseData.ts`,
  `route.ts`. This status-per-section convention is a useful precedent
  for a DataOps AI status/health API.
- Query errors are logged server-side with table + error code/message
  only ("never a key or a URL") and swallowed into the `status` object
  rather than failing the whole request — **VERIFIED**, `logQueryError()`
  in both `fetchPulseData.ts` and `data.ts`.
- The Air Quality page instead queries Supabase **directly from a
  server-rendered loader** (`loadAirQuality()`), not through an internal
  API route — two different conventions coexist in the same codebase
  (per-feature route API for Pulse, direct loader for Air Quality) —
  **VERIFIED**, compare `src/app/api/pulse/data/route.ts` vs.
  `src/app/air-quality/data.ts`.
- No shared/generic data-fetching library (no SWR/React Query in
  `package.json` dependency list observed) — hooks use plain
  `useEffect`/`useState` — **VERIFIED** (absence from `package.json`
  grep).

### Auth model
- **No user authentication exists anywhere in this frontend.** Both
  dashboards are fully public, read-only, using Supabase anon/publishable
  keys exposed as `NEXT_PUBLIC_*` env vars — **VERIFIED**, `.env.example`,
  `src/lib/supabase.ts`, `src/lib/air-quality-supabase.ts`. The only
  other credential in the app is `RESEND_API_KEY` for the contact form
  (unrelated to pipelines) — **VERIFIED**, `.env.example`.
- Implication for DataOps AI: there is **no existing auth pattern to
  reuse** from this repo for an internal ops/incident tool. If DataOps AI
  needs authenticated access (likely, since it is an internal ops tool,
  not a public dashboard), that is a net-new design decision for
  data-architect/backend-engineer, not an extension of existing portfolio
  conventions.

### Whether/how it already surfaces pipeline run metadata
- **Yes, partially, for both pipelines already** — this is an important
  finding for avoiding duplicate work:
  - Market Pulse: `usePipelineHealth()` reads `pipeline_runs` (latest 10
    runs + live Realtime inserts) and the dedicated
    `PipelineHealthPanel.tsx` component renders them — **VERIFIED**.
  - Air Quality: `loadAirQuality()` reads the single latest row of
    `air_quality_pipeline_runs` (`order('started_at', desc).limit(1)`) to
    show run status/freshness on the dashboard — **VERIFIED**,
    `data.ts` lines 365–370, 554–570.
  - Both are **read-only, presentational** views for a single pipeline's
    own data — they do not do cross-pipeline correlation, alerting,
    incident detection, root-cause analysis, or historical trend/anomaly
    analysis across runs. This confirms DataOps AI's differentiated scope
    rather than duplicating it.
- The portfolio repo keeps its own hand-written "data contract" doc,
  `docs/pipeline/README.md`, describing what it reads from each pipeline's
  Supabase project, explicitly stating "the pipeline repository owns
  these tables, their migrations and their ingestion. Nothing here is
  applied from this repository" — **VERIFIED**, confirms both pipelines
  are independently owned and the frontend (and by extension DataOps AI)
  must treat their schemas as external contracts, not something it
  controls or migrates.
- No link/embed to a DataOps-AI-style dashboard exists yet (expected,
  since DataOps AI doesn't exist yet); `project-links.ts` currently only
  holds links to the Air Quality GitHub repo and its live URL —
  **VERIFIED**, `src/config/project-links.ts`.

---

## Summary table: run-metadata schema comparison

| Aspect | `air_quality_pipeline_runs` (Air Quality) | `pipeline_runs` (Market Pulse) |
|---|---|---|
| Schema source | **VERIFIED** SQL (`supabase/schema.sql` + migrations) | **NOT FOUND** — inferred from code |
| Write mode | Insert at start (`status='running'`), PATCH at end | Single insert, after the run completes |
| Correlator | `run_id` (client UUID) + `id` (identity PK) | `id` (assumed identity PK, unverified) |
| Per-source status | 2 dedicated status+count column pairs (Google, Open-Meteo) | 1 jsonb boolean map, 3 keys |
| Error detail | JSON array of `{district, stage, error}` (partial) or string (crash) | Single semicolon-joined string, unstructured |
| Timestamps | `started_at`, `ended_at` (nullable) | `run_at` only + `duration_ms` (no explicit end timestamp) |
| Row volume | One row per run (hourly → ~720/month) | One row per run (every 15 min → ~2,880/month); per the portfolio proposal doc, ~1,841 rows existed at time of writing |
| Retry/backoff in ingestion | Yes, 4 attempts with jittered backoff | None |
| Cadence declared | cron hourly, min 7 | cron every 15 min |
| Concurrency guard | Yes (`cancel-in-progress: false` group) | None declared |

## What could not be determined (needs a human / further access)

1. **Exact live schema of `pipeline_runs`, `crypto_prices`,
   `exchange_rates`, `vn_indices`** in Market Pulse's Supabase project —
   no SQL exists in the repo; only Python insert/select calls were
   available. A column could exist in production that no code path here
   touches, or a column assumed present (e.g., `id`) could be named
   differently.
2. **Exact RLS policy definitions for Market Pulse's Supabase project** —
   inferred only from a code comment in the portfolio repo, not from SQL.
3. Whether a cleanup/dead-man's-switch mechanism exists for
   `air_quality_pipeline_runs` rows stuck in `status='running'` — no
   such mechanism was found in either repo; **ASSUMPTION** that none
   exists.
4. Whether DataOps AI will be given its own Supabase credentials (new
   anon keys, or a new read-only Postgres role) for each of the two
   projects — not a repo question, an operational/access decision for the
   project owner.
5. Current production values of any `.env`/secrets — intentionally not
   read; only variable *names* were recorded (`SUPABASE_URL`,
   `SUPABASE_SERVICE_ROLE_KEY`, `GOOGLE_MAPS_API_KEY`,
   `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`,
   `NEXT_PUBLIC_AIR_QUALITY_SUPABASE_URL`,
   `NEXT_PUBLIC_AIR_QUALITY_SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_KEY`,
   `RESEND_API_KEY`).

## File-path index (for data-architect / backend-engineer follow-up)

- Air Quality: `.github/workflows/update-air-quality.yml`,
  `scripts/fetch_air_quality_weather.py`, `supabase/schema.sql`,
  `supabase/migrations/20261111120000_add_hourly_history.sql`,
  `supabase/migrations/20261111120100_hourly_history_retention.sql`,
  `sample.env`, `requirements.txt`, `docs/architecture.md`.
- Market Pulse: `.github/workflows/pipeline.yml`, `pipeline/run.py`,
  `pipeline/store.py`, `pipeline/fetch_crypto.py`,
  `pipeline/fetch_exchange.py`, `pipeline/fetch_vnindex.py`,
  `.env.example`, `requirements.txt`, `README.md` (only schema reference
  that exists, informal).
- Portfolio: `src/lib/supabase.ts`, `src/lib/air-quality-supabase.ts`,
  `.env.example`, `src/app/api/pulse/data/route.ts`,
  `src/app/api/pulse/data/fetchPulseData.ts`,
  `src/components/pulse/hooks/usePipelineHealth.ts`,
  `src/components/pulse/hooks/normalizeRun.ts`,
  `src/app/air-quality/data.ts`, `docs/pipeline/README.md` (informal
  cross-repo data contract), `docs/proposals/pulse-market-history.md` +
  `.sql` (unapplied proposal for history tables).
