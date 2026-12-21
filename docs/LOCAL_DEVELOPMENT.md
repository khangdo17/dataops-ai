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
python3 -m pytest tests/ci            # or: uvx --with pytest pytest tests/ci
uv run --project backend python tools/drift/check_drift.py
```

## Where the truth lives
Migrations (`backend/dataops_ai/data_plane/migrations/`) and the generated OpenAPI are authoritative; `docs/DATA_MODEL.md` / `docs/API_SPEC.md` explain them. Changing a table or endpoint means updating `docs/schema/phase1_*.json` in the same PR (`tools/drift/check_drift.py` fails otherwise). Phase 1 ownership/contract: `docs/PHASE1_CONTRACT.md`.
