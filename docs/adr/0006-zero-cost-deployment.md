# ADR 0006 — Zero-cost deployment architecture and auth compatibility

**Status:** Proposed — design only. Nothing is provisioned or deployed. Facts below were checked on 2026-12-21 against the sources named; re-verify before provisioning (limits change).

## Context
The owner has no VPS and a $0/month budget. Target: Vercel Hobby (frontend), Render Free + Docker (backend), Neon Free Postgres + pgvector (DB), GitHub Actions (CI/CD and scheduled jobs), Docker Compose locally. Domains: `dataops.khangdo.dev` (frontend), `api.dataops.khangdo.dev` (API).

## Decision
```
Browser ── https://dataops.khangdo.dev ──> Vercel (Next.js)
   │  fetch(credentials) same-SITE, cross-origin, explicit CORS
   └──── https://api.dataops.khangdo.dev ─> Render Free (Docker, 1 instance, sleeps after 15 min idle)
                                                 │  psycopg (pooled URL for app, direct URL for locks/migrations)
GitHub Actions cron ──python -m dataops_ai.cli jobs run──> Neon Free Postgres (+pgvector)   [external scheduler mode]
```
Local development stays Docker Compose with the in-process scheduler (`SCHEDULER_MODE=local`).

## Free-tier feasibility (verified vs. not)
| Service | Verified facts (source) | Consequence |
|---|---|---|
| Render Free | 750 instance-hours/workspace/month; spins down after 15 min without inbound traffic; spin-up "about one minute"; ephemeral filesystem; may restart at any time; one instance, no persistent disk; custom domains + managed TLS supported; SMTP ports 25/465/587 blocked; free Postgres expires after 30 days (we do not use it) — render.com/docs/free. Docker on the free page: **not mentioned either way**; confirm in the dashboard before relying on it. | Cold start ~1 min on first request; in-memory state (login throttle) is lost on restart/sleep; no email features; one always-on service roughly fits 750 h but we expect it to sleep. |
| Neon Free | Per Neon's FAQ (updated Nov 2026, found via search, **not fetched directly**): 100 CU-hours/project/month, 1 GB storage/project, fixed 5-minute autosuspend, pgvector + HNSW included, writes fail (no overage billing) past 1 GB. Older pages show different numbers. | Compute quota is the binding constraint (below). 1 GB limits retained history and embeddings; retention jobs required. Re-check neon.com/pricing before provisioning. |
| Vercel Hobby | Limits fetched from vercel.com/docs/plans/hobby: 100 GB Fast Data Transfer, 1M function invocations, 300 s max function duration, 50 domains/project; exceeding a limit pauses the feature for 30 days. Hobby is for personal, non-commercial use per Vercel's fair-use docs (found via search; the Hobby page itself did not state it). | A personal portfolio project fits; a commercial use would not. |
| GitHub Actions | Public repos: standard runners free. Private Free plan: $12/month included compute (≈2,000 Linux minutes by arithmetic from $0.006/min, not a figure GitHub states). Shortest cron interval 5 minutes; runs can be delayed or dropped under load; scheduled workflows in public repos are auto-disabled after 60 days without repo activity (docs.github.com; schedule page read via summary, so treat as unverified against the original text). | Cadence ≥15 min; repo should be public or cadence ≥30 min; a keep-alive/activity plan is needed; scheduled freshness is best-effort, not an SLA. |

### Neon compute-budget arithmetic (estimate, not a measurement)
Assume the smallest compute is 0.25 CU (not verified) and a job run keeps the DB awake ≈1 min + the fixed 5 min suspend delay ≈6 min awake per run. Awake fraction: every 5 min → always on (730 h × 0.25 = ~182 CU-h, **exceeds 100 around day 16**); every 15 min → ~40% (~73 CU-h); every 30 min → ~20% (~36 CU-h). Operator browsing adds to this. **Decision: schedule no tighter than 15 min (default 30 min)**, and keep platform health checks off the database (see below). Measure real CU-hours in the Neon console during Phase 2 before trusting this table.

### Rules that follow
1. **Render health check path is `/healthz` (no DB).** `/readyz` touches the DB and would keep Neon awake and burn quota; use it only manually/CI.
2. **Two DB URLs**: `DATABASE_URL` (Neon pooled, transaction mode) for the API; `DATABASE_URL_DIRECT` (unpooled) for Alembic, job advisory locks (session-level locks do not work through a transaction pooler). Engine keeps `pool_pre_ping` for suspended/resumed computes.
3. **Migrations are not run on every Render boot in production** unless acceptable: the container entrypoint currently runs `alembic upgrade head` (fine for dev/Compose). For Render, run migrations from a GitHub Actions deploy step against the direct URL, then deploy. (Entrypoint stays as is; an `RUN_MIGRATIONS_ON_START=false` switch is a Phase 2 task, not built.)
4. **Scheduled jobs never call the sleeping API**; they run the CLI directly against Neon (ADR 0007).
5. `pgvector`: created by a later-phase migration (`CREATE EXTENSION vector`); the local image already ships it.

## Authentication deployment compatibility
Current design: refresh cookie `HttpOnly; SameSite=Strict; Path=/api/v1/auth; Secure(prod)`, no `Domain` attribute, CSRF custom header on refresh/logout, explicit CORS origins, access token in memory.
- **Option A (chosen): same registrable domain, custom domains on both services.** `dataops.khangdo.dev` and `api.dataops.khangdo.dev` share the registrable domain `khangdo.dev`, so requests between them are **same-site** and `SameSite=Strict` cookies are sent on credentialed `fetch`. Cookie stays **host-only** on the API host (no `Domain=.khangdo.dev`, which would expose it to the portfolio and every other subdomain). CORS allows exactly `https://dataops.khangdo.dev`. CSRF header unchanged. Production config is now validated: `APP_ENV=prod` requires `COOKIE_SECURE=true` and https-only origins (tested).
- **Option B (fallback, not built): same-origin proxy through Next.js rewrites** (`/api/*` → Render). Cookie then belongs to the frontend origin, CORS disappears. Costs: all API traffic and the 1-minute cold start flow through Vercel's proxy (timeouts and Fast Origin Transfer quota), and the API is no longer independently reachable for CLI/other clients. Use only if A is impossible.
- **Rejected: `SameSite=None`** or widening `Domain` to make cross-site hosting work. Consequence: the default hostnames `*.onrender.com` and `*.vercel.app` are different sites (public suffixes), so **login does not work on them or on Vercel preview deployments**; production and any preview that needs login must use the custom domains. This is deliberate.
- **Refresh after page reload** works by calling `/auth/refresh` (cookie is sent; no JS-readable state). If Render is asleep the first call takes ≈1 min, so the frontend must show a "waking the service" state and must not treat a slow/failed network call as a logout. Not built yet — a Phase 2 frontend task (the current UI redirects to `/login` on refresh failure).
- Possible later hardening (not done): `__Secure-` cookie name prefix.

## Alternatives considered
Render Free Postgres (expires after 30 days), Supabase free tier (also pauses; the project avoids coupling to Supabase for its own DB), Fly/Railway (not free), a keep-alive pinger for Render (against Render's intent per community guidance, and it burns the 750 hours and the Neon quota), Vercel serverless Python for the API (cold starts, no APScheduler, would split the architecture).

## Consequences
The system is demonstrably deployable at $0 but with real trade-offs: ~1 min cold starts, best-effort scheduling, a 15-minute freshness floor, 1 GB storage, and no login on default/preview hostnames. The recruiter-facing **public demo must not depend on the backend being awake** (ADR 0004 already serves pre-generated static data; Phase 6 should host it so a sleeping API does not break the first impression — design item for Phase 6).
