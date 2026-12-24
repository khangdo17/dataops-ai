# DataOps AI

Observability, deterministic incident detection, evidence-cited investigation and human-approved
recovery for independent data pipelines, without becoming a runtime dependency of any of them.

**Status (2026-12-24): deployed.** Public demo: <https://dataops.khangdo.dev/demo>. The API runs at
`api.dataops.khangdo.dev` (health check verified; operator sign-in in production not yet verified).
Everything runs on synthetic data with an offline rule-based investigator. No real upstream pipeline
has been connected and the AI quality targets were not met (see [Evaluation](#evaluation-results)).
Details: [deployment status](docs/DEPLOYMENT.md#current-status-2026-12-24).

![Public demo dashboard](docs/screenshots/redesign/demo-light-1440.png)

## What it does

DataOps AI is built to watch two existing pipelines, an hourly air-quality ingestion and a
15-minute market-data ingestion (both GitHub Actions + Supabase Postgres), by read-only polling.

| Capability | How it works |
|---|---|
| Pipeline monitoring | Canonical run and per-source model, idempotent sync with watermarks, computed health and freshness |
| Incident detection | Deterministic rules: failed run, stuck run, partial-failure streak, freshness breach, connector unreachable, unrecognised status |
| Investigation | Operator-triggered, hybrid retrieval over runbooks (pgvector + full text), every hypothesis must cite evidence that exists |
| Recovery | Advisory: recommend, propose, approve, execute (separate scope), validate against stored runs, resolve. Enforced by database constraints and an append-only audit |
| Failure lab | Six scenarios on simulated pipelines, structurally isolated from real ones by composite foreign keys |

## Demo walkthrough

`/demo` needs no account. It is a recording exported from the real API, bundled into the frontend:
no backend, database or model is involved when you view it.

1. Open the dashboard: two pipelines, run history, freshness, six incidents.
2. Start **Pipeline failure** and step through detection, investigation with citations,
   recommendation, approval, simulated recovery, validation and resolution.
3. Read the incident and recovery audit timeline that builds up as you go.

![Guided walkthrough, recovery step](docs/screenshots/redesign/demo-recovery-light-1440.png)

The signed-in operator area runs the same flow live against your local backend
(**Simulation** → pick a scenario → open the incident).

![Operator incident view, approved recovery](docs/screenshots/redesign/op-recovery-approved-1440.png)

## Architecture

```mermaid
flowchart LR
  subgraph Sources["Source pipelines (independent)"]
    A[Air quality]; M[Market pulse]
  end
  subgraph API["FastAPI modular monolith (single process)"]
    I[Intelligence plane<br/>retrieval + investigation] --> C[Control plane<br/>detection, incidents,<br/>recovery, simulation]
    C --> D[Data plane<br/>collectors, repository]
  end
  D -. "read-only pull (off by default)" .-> Sources
  D --> P[(PostgreSQL + pgvector)]
  UI[Next.js operator UI] --> API
  Demo[Static public demo] -. "recorded export, no runtime calls" .- UI
```

Dependencies point one way (Intelligence → Control → Data) and CI enforces it. The AI plane cannot
change incident state or reach recovery execution.

**Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16 + pgvector, Next.js 16,
React 19, TypeScript, Radix UI, Lucide, Docker Compose, GitHub Actions.

## Verified test results

Run locally on 2026-12-24; CI runs the same suites on every pull request.

| Check | Result |
|---|---|
| Backend tests (real Postgres) | 741 passed |
| Frontend tests | 92 passed; lint, typecheck and production build clean |
| Fresh clone → `docker compose up` on an empty volume | healthy; demo and operator flow completed in headless Chrome |
| Production public demo (headless Chrome, 2026-12-24) | six walkthroughs resolved, light and dark, desktop and phone widths; no request outside the site |
| Production-mode container | secure strict cookie, exact-origin CORS, API docs disabled, about 77 MiB idle memory |

## Evaluation results

Frozen datasets, frozen thresholds, synthetic data, small samples. Nothing was retuned afterwards.

| Criterion | Required | Measured | |
|---|---|---|---|
| Retrieval recall@5 (real embeddings) | ≥ 0.80 | 0.7875 | missed |
| Irrelevant-query rejection | ≥ 0.90 | 0.875 | missed |
| Root-cause accuracy (6 cases) | ≥ 0.70 | 0.667 | missed |
| Citation validity (live run) | ≥ 0.95 | 1.00 | met |
| End-to-end live generation | frozen criteria | not run | unmeasured |

Do not read this as validated AI root-cause analysis. Details:
[acceptance exceptions](docs/PHASE4_ACCEPTANCE.md),
[retrieval](eval/FINAL3_RETRIEVAL_RESULT.md), [live run](eval/LIVE_EVAL_REPORT.md).

## Security and resource controls

- Read-only, pull-based integration; real upstream access is off behind three separate gates.
- Recovery never calls a pipeline. A simulated pipeline can only use the mock executor, a real one
  only a human attestation; the database rejects anything else.
- Live LLM use needs explicit gates, a key in the environment, a price row and a budget, with cost
  reserved before each call. Default: off, budget 0.
- JWT access token in memory, `HttpOnly; SameSite=Strict` refresh cookie, CSRF header, explicit CORS
  origins, login throttling, roles plus a separate `recovery:execute` scope.
- The public demo makes no request to the backend, so visitors cannot spend money or write data.

## Run locally

```bash
cp .env.example .env    # set BOOTSTRAP_ADMIN_EMAIL and BOOTSTRAP_ADMIN_PASSWORD
docker compose up --build
```

Frontend http://localhost:3000 (demo at `/demo`), backend http://localhost:8000. To run recovery
steps, create an operator with the execute scope:

```bash
docker compose exec backend python -m dataops_ai.cli create-operator \
  --email you@example.com --role admin --recovery-execute
```

Tests and database setup: [local development](docs/LOCAL_DEVELOPMENT.md). Regenerate the demo
recording with `tools/demo/export_demo.py` (instructions in the file).

## Deployment

Runs at $0/month: Vercel Hobby (frontend), Render Free (API), Neon Free (database). Status and
steps: [deployment guide](docs/DEPLOYMENT.md).

## Known limitations

- Never run against the real upstream pipelines; behaviour on their real data is unverified.
- AI quality targets missed; the default investigator is a rule-based stand-in, not a model.
- Free tiers: about a one-minute backend cold start, best-effort scheduling, 1 GB database.
- One backend process by design; login throttling and rate limits are in memory and reset on
  restart. They bound a single client, not a distributed flood.
- Any request that reaches a sleeping backend wakes it, and start-up wakes the database.
- No pagination beyond the first page in the newer operator views.
- The interface has not been tested on physical devices, Safari, Firefox or a screen reader.
- A pipeline whose latest run failed reads "Failed" (and `is_breached`) even while its timeline is
  still within the freshness limit.

## Documentation

Design: [system](docs/SYSTEM_DESIGN.md), [data model](docs/DATA_MODEL.md), [API](docs/API_SPEC.md),
[AI agent](docs/AI_AGENT_DESIGN.md), [security](docs/SECURITY.md), [roadmap](docs/ROADMAP.md),
[decision records](docs/adr/). The generated OpenAPI and the migrations are the source of truth.
