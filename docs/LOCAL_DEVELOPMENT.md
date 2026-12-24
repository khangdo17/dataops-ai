# Local development (Phase 1)

Prerequisites: Docker (Compose v2), and for work outside containers: [uv](https://docs.astral.sh/uv/) (Python 3.12 is installed by uv) and Node 22 + npm.
All credentials here are local placeholders; nothing in this repo contacts either upstream pipeline.

## Run the whole stack
```bash
cp .env.example .env          # the only manual step; edit the placeholders if you like
docker compose up --build     # db + backend (migrates, bootstraps admin) + frontend
```
- Frontend: http://localhost:3000 (log in with `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` from `.env`)
- Backend: http://localhost:8000 (`/healthz`, `/readyz`, interactive API docs at `/docs` when `APP_ENV=dev`)
- Postgres: `127.0.0.1:5432` (credentials from `.env`)
- Reset everything: `docker compose down -v`

The backend runs as a **single process** on purpose (`docs/SYSTEM_DESIGN.md` §14). Do not scale it with `--scale`.

## Create more operators (viewer / operator / admin)
```bash
docker compose exec backend python -m dataops_ai.cli create-operator --email viewer@example.local --role viewer
# prompts for the password; or: printf '%s' "$PW" | ... --password-stdin ; add --recovery-execute for an admin scope
```

## Backend without containers
```bash
docker compose up -d db
cd backend && uv sync
export DATABASE_URL=postgresql+psycopg://dataops:dataops_local_dev_only@localhost:5432/dataops APP_ENV=dev JWT_SECRET=local-dev-jwt-secret-0123456789abcdef-notforprod
uv run alembic upgrade head
uv run uvicorn dataops_ai.api.app:create_app --factory --reload
```

## Checks (same commands CI runs)
```bash
# backend (DB-backed tests need DATABASE_URL; REQUIRE_DB_TESTS=1 turns "skipped" into "failed")
cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest && uv run lint-imports
# frontend
cd frontend && npm ci && npm run lint && npm run typecheck && npm test && npm run build
# repo-level: import boundaries + schema/API drift (after `alembic upgrade head`)
uv run --project backend pytest tests/ci   # needs the backend env (Python 3.12) and DATABASE_URL for the drift-negative tests
uv run --project backend python tools/drift/check_drift.py
```

## Where the truth lives
Migrations (`backend/dataops_ai/data_plane/migrations/`) and the generated OpenAPI are authoritative; `docs/DATA_MODEL.md` / `docs/API_SPEC.md` explain them. Changing a table or endpoint means updating `docs/schema/phase1_*.json` in the same PR (`tools/drift/check_drift.py` fails otherwise). Phase 1 ownership/contract: `docs/PHASE1_CONTRACT.md`.


## Scheduler and jobs (Phase 1.1)
`SCHEDULER_MODE` selects exactly one owner: `local` (backend runs APScheduler; Compose default), `external` (GitHub Actions calls the CLI; backend schedules nothing — cloud design only, no workflow added yet), `off`.
```bash
docker compose exec backend python -m dataops_ai.cli jobs list
docker compose exec backend python -m dataops_ai.cli jobs run purge-expired-refresh-tokens --manual   # unattended runs need SCHEDULER_MODE=external
```
`jobs run` exit codes: 0 ok/skipped (another run holds the advisory lock), 1 job failed, 2 refused. Locks need `DATABASE_URL_DIRECT` when `DATABASE_URL` is a transaction pooler (cloud only; empty locally).

## Known limitations
- Login throttling is in-memory: resets on restart/sleep, per process (ADR 0005 §6).
- Refresh: replaying a logged-out token or racing two tabs gives a plain 401 (no global logout); replaying a rotated token after 10 s revokes all sessions.
- `GET /readyz` checks the database; point platform health checks at `/healthz` so a free Neon database can sleep (ADR 0006).
- Login only works from same-site origins over the configured CORS origin; it will not work on `*.onrender.com` / `*.vercel.app` in production (deliberate, ADR 0006).
- Images are pinned by digest. To bump one: pull the new tag, copy `docker buildx imagetools inspect <image:tag>` digest into the Dockerfile/compose/CI (a `tests/ci` check fails on unpinned images). apt/pip/npm packages inside images are pinned only through lockfiles.

## Metadata collection (Phase 2, synthetic data only)
```bash
docker compose exec backend python -m dataops_ai.cli registry list            # seeded automatically at container start
docker compose exec backend python -m dataops_ai.cli jobs run collect-metadata --manual
docker compose exec backend python -m dataops_ai.cli jobs run reconcile-metadata --manual
docker compose exec backend python -m dataops_ai.cli registry set-freshness --slug market_pulse --seconds 4500
```
- `CONNECTOR_MODE=fixture` (default) reads synthetic runs shipped in `backend/dataops_ai/data_plane/collectors/fixtures/`; **no network, no credentials**. The fixtures are static and dated 2026-12-14, so the dashboard correctly shows both pipelines as *breached* (stale) — that is the fixture, not a bug. Rebasing timestamps was rejected because it would change content hashes every cycle.
- `CONNECTOR_MODE=http` needs `ALLOW_UPSTREAM_ACCESS=true`, a real (non-`unconfigured-`) project ref and a read-only key in the env var named by the registry credential reference. Not to be used until the owner approves.
- `COLLECTION_ENABLED=false` turns the jobs into no-ops. Locally the in-process scheduler runs `collect-metadata` every 30 minutes.
- External scheduler workflow (disabled): `docs/SCHEDULED_COLLECTION.md`.
- UI: http://localhost:3000 shows the pipeline overview (three-way health badge) and `/pipelines/<slug>` detail. If the backend is down the UI shows "Waking the service…" and keeps the session.

## Incident detection (Phase 3, synthetic data only)
```bash
docker compose exec backend python -m dataops_ai.cli jobs run collect-metadata --manual
docker compose exec backend python -m dataops_ai.cli jobs run detect-incidents --manual   # safe to repeat
docker compose exec backend python -m dataops_ai.cli detection list                      # severities, enabled, auto-resolve, settings
docker compose exec backend python -m dataops_ai.cli detection set-rule --type run_failed --severity warning
docker compose exec backend python -m dataops_ai.cli registry set-thresholds --slug market_pulse --partial-streak 3 --connector-failures 3
```
UI: http://localhost:3000/incidents. With the static fixtures (dated 2026-12-14) detection correctly raises a `freshness_sla_breach` per pipeline once a recent poll exists; run-based rules only consider runs from the last 24 h (`run_age_limit_seconds`), so they are exercised by tests, not the demo. An incident you close while its condition persists is reopened on the next tick (intended, ADR 0011 #11). `COLLECTION_ENABLED=false` makes the detector a no-op.

## AI investigation (Phase 4, offline provider only)
Off unless `INTELLIGENCE_ENABLED=true` (Compose sets it, with `LLM_PROVIDER=offline`: deterministic, zero cost, no network, labelled "offline" in the UI). Typical flow: `docker compose exec backend python -m dataops_ai.cli kb index --offline --synthetic`, open an incident, click **Investigate**. Budgets default to 0 and `LLM_LIVE_ENABLED=false`; there is nothing to configure for the offline demo and no key is needed. Model proposal and prices (not yet approved for live use): `docs/AI_MODEL_SELECTION.md`. Offline evaluation: `eval retrieval` and `eval offline` CLI commands; the live evaluation runner exists but has never been run live: owner steps in `docs/LIVE_EVAL_RUNBOOK.md` (`eval live --plan` and `--rehearsal` need no key).


## Isolated databases (Phase 4.2)

Never run the backend tests against a database that holds evaluation evidence. Use two throwaway
databases in the same container:

```
docker exec dataops-ai-db-1 psql -U dataops -d postgres -c 'create database dataops_test'
docker exec dataops-ai-db-1 psql -U dataops -d dataops_test -c 'create extension if not exists vector'
export DATABASE_URL=postgresql+psycopg://dataops:dataops_local_dev_only@localhost:5432/dataops_test REQUIRE_DB_TESTS=1
```
`dataops_scratch` is the same for read-only diagnostics (`eval retrieval --embedding-cache ...`).
`tests/_dbguard.py` makes pytest exit with code 4 if `DATABASE_URL` points at a database whose
`llm_usage` holds non-offline rows or whose `eval_run` holds live runs.

## Images and knowledge base

The backend image builds from the repository root (`backend/Dockerfile`, allow-listed by the root
`.dockerignore`) so that `knowledge/` is baked in. With `KB_INDEX_ON_START=true` the container indexes
it at startup with the offline embedder. Leave it false on a database holding paid embeddings.
