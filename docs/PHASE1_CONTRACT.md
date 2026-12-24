# Phase 1 — File Ownership & Frozen Auth Contract

Working record for Phase 1 (Project Foundation). Frozen at checkpoint 3; a change needs Team Lead sign-off.
Design rationale stays in `API_SPEC.md` §2–§4.1 / `DATA_MODEL.md` §2 / `SECURITY.md` §3; once code exists, **Alembic migrations and FastAPI/Pydantic (OpenAPI) are the executable truth** (`SYSTEM_DESIGN.md` §16).

## 1. Exclusive file ownership

| Owner | Paths |
|---|---|
| Backend Foundation Engineer | `backend/**` (app modules, SQLAlchemy models, Alembic migrations, auth, backend tests, `backend/Dockerfile`, `backend/pyproject.toml`, lockfile) **except** `backend/.importlinter` |
| Frontend Foundation Engineer | `frontend/**` (app, API client, tests, `frontend/Dockerfile`, package.json, lockfile) |
| Team Lead | everything else: `docker-compose.yml`, `.env.example`, `.gitignore`, `.github/**`, `tools/**`, `tests/ci/**`, `backend/.importlinter`, `docs/**`, `README.md`, `CLAUDE.md` |

Teammates propose changes to Team Lead-owned files by message; they never edit them.

## 2. Command contract (CI and Compose rely on these exact names)

Backend (`cd backend`, uv-managed, Python 3.12): `uv sync --frozen` · `uv run ruff check .` · `uv run ruff format --check .` · `uv run pytest` (unit tests need no DB; integration tests read `DATABASE_URL`, skip-with-reason never silently pass when it is unset in CI: set `REQUIRE_DB_TESTS=1` to make missing DB a failure) · `uv run lint-imports` (config `backend/.importlinter`, Team Lead) · `uv run python -m dataops_ai.openapi_export` (prints OpenAPI JSON to stdout) · `uv run alembic upgrade head`.
Backend image: listens on 8000, entrypoint runs `alembic upgrade head`, optional bootstrap admin, then `uvicorn --workers 1` (single-process MVP constraint, `SYSTEM_DESIGN.md` §14).

Frontend (`cd frontend`, Node 22, npm): `npm ci` · `npm run lint` · `npm run typecheck` · `npm test` · `npm run build`. Image: Next.js standalone output, listens on 3000; build-arg/env `NEXT_PUBLIC_API_BASE_URL` (default `http://localhost:8000`).

Package layout: `backend/dataops_ai/{data_plane,control_plane,intelligence_plane,api}`; migrations in `backend/dataops_ai/data_plane/migrations/`; models in `data_plane/models/`. Phase 1 puts only auth/config/health code in `api/`; the three plane packages exist as empty importable packages (`__init__.py` + docstring) — no business logic.

## 3. Environment variables (Team Lead owns `.env.example`)

`DATABASE_URL` (`postgresql+psycopg://…`), `JWT_SECRET` (≥32 chars; app refuses to start if unset/placeholder when `APP_ENV != "dev"`), `ACCESS_TOKEN_TTL_SECONDS=900`, `REFRESH_TOKEN_TTL_DAYS=7`, `APP_ENV` (`dev`|`test`|`prod`), `COOKIE_SECURE` (`false` locally), `CORS_ALLOWED_ORIGINS` (comma list, explicit — never `*`), `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` (if both set and the email does not exist, create an `admin` with `recovery_execute_scope=false`; idempotent; never overwrites).

## 4. Frozen auth API contract (base `/api/v1`)

Operational endpoints (unversioned, unauthenticated; `/readyz` is token-gated in prod, ADR 0005 amendment): `GET /healthz` → `200 {"status":"ok"}` (liveness, touches nothing); `GET /readyz` → `200 {"status":"ready","checks":{"database":"ok","migrations":"ok"}}` or `503` `{"status":"not_ready","checks":{...}}` with failing checks as `"fail"` (status string `not_ready` is fixed, resolved in Phase 1.1) (DB reachable + `alembic_version` equals code head). No secrets or exception text in either body.

| Method | Path | Min role | Behaviour |
|---|---|---|---|
| POST | `/auth/login` | — | body `{email, password}` → `200 {access_token, token_type:"bearer", expires_in}`; sets cookie. |
| POST | `/auth/refresh` | — | needs refresh cookie **and** header `X-DataOps-CSRF: 1`; rotates; → `200` same body as login + new cookie. |
| POST | `/auth/logout` | viewer | bearer + header `X-DataOps-CSRF: 1`; revokes the presented refresh token (cookie) → `204`, clears cookie. |
| GET | `/auth/me` | viewer | `{id, email, role, recovery_execute_scope}` |

Rules:
- **Access token**: JWT HS256, claims `sub` (operator uuid), `role`, `scope` (list; `["recovery:execute"]` only if flag true AND role is `admin`, else `[]`), `iat`, `exp`, `jti`, `typ:"access"`. Verification pins the algorithm and requires `exp`,`sub`,`typ`. **Authorization never trusts token claims for role**: the dependency loads the account row per request and rejects if missing/inactive; role/scope come from the row.
- **Refresh cookie**: name `refresh_token`, opaque random (≥256 bit), `HttpOnly`, `SameSite=Strict`, `Path=/api/v1/auth`, `Secure` per `COOKIE_SECURE`, `Max-Age` 7 days. Only the SHA-256 hash is stored (`refresh_token.token_hash`). Rotated on every refresh: new row with `rotated_from_id` = old; old row gets `revoked_at`. **Reuse detection (amended in Phase 1.1, ADR 0005 §3)**: a token that was *rotated* and is replayed more than 10 s after its replacement was issued revokes every active refresh token of that account and returns 401 `AUTH_REFRESH_REUSED`. A replay within the 10 s grace window (e.g. two tabs refreshing at once) and a replay of a token revoked by *logout* (never rotated) return plain 401 `AUTH_REFRESH_INVALID` with no cascade and no new token. Expired/unknown → 401 `AUTH_REFRESH_INVALID`.
- **Passwords**: argon2id (argon2-cffi defaults or stronger). Login is constant-ish time for unknown emails (verify against a dummy hash). Inactive accounts fail exactly like bad credentials. Failure message is always generic (`AUTH_INVALID_CREDENTIALS`, 401).
- **Login throttling** (single-process in-memory is acceptable for MVP, `SYSTEM_DESIGN.md` §14): 5 failures / 15 min per (lower-cased email, client IP) → `429 AUTH_RATE_LIMITED` with `Retry-After`.
- **Central authz** in `api/auth/security.py`: `get_current_operator`, `require_role("viewer"|"operator"|"admin")` (hierarchy viewer<operator<admin), `require_scope("recovery:execute")` (requires admin role + flag). No per-handler ad-hoc role checks. Nothing in the intelligence plane may be able to import these recovery-scope helpers' execute path (n/a in Phase 1; boundary test covers `intelligence_plane`).
- **Error envelope** exactly per `API_SPEC.md` §3 (`{"error":{"code","message","details","request_id"}}`), including 401/403/404/422/429 and unhandled 500 (no stack traces). 401 carries `WWW-Authenticate: Bearer`. Codes: `AUTH_INVALID_CREDENTIALS`, `AUTH_TOKEN_MISSING`, `AUTH_TOKEN_INVALID`, `AUTH_TOKEN_EXPIRED`, `AUTH_REFRESH_INVALID`, `AUTH_REFRESH_REUSED`, `AUTH_FORBIDDEN`, `AUTH_CSRF_REQUIRED` (403), `AUTH_RATE_LIMITED`, `VALIDATION_ERROR`, `NOT_FOUND`, `INTERNAL_ERROR`. Every response carries `X-Request-ID`.
- **CORS**: explicit origins from env, `allow_credentials=True`, headers limited to `Authorization, Content-Type, X-DataOps-CSRF`.
- **Logging**: never log passwords, tokens, cookies or `Authorization` headers.
- **Operator CLI**: `python -m dataops_ai.cli create-operator --email E --role viewer|operator|admin [--recovery-execute]` (password from `--password-stdin` or interactive prompt; never as argv).

Frontend contract: access token held **in memory only** (never localStorage/sessionStorage/cookies set by JS); on page load the app calls `/auth/refresh` to restore a session; the API client retries a 401 once after a single-flight refresh, then redirects to `/login`. Routes: `/login`, `/` (protected placeholder showing `/auth/me`, a manual "Refresh session" button, "Log out"). All requests use `credentials: "include"`; refresh/logout send `X-DataOps-CSRF: 1`.

## 5. Phase 1 database scope
Migration `0001` creates **only** `operator_account` and `refresh_token` exactly per `DATA_MODEL.md` §2 (plus `CHECK` on `role`; `alembic_version`). No Phase 2+ tables, no `vector` extension yet. Timestamps `timestamptz`; `updated_at` maintained by the application.

## 6. Phase 1.1 additions
Env: `SCHEDULER_MODE` (`off`|`local`|`external`, default `off`; Compose uses `local`), `DATABASE_URL_DIRECT` (optional unpooled URL). `APP_ENV=prod` additionally requires `COOKIE_SECURE=true` and https-only `CORS_ALLOWED_ORIGINS`. CLI: `python -m dataops_ai.cli jobs list | run NAME [--manual]`. Job framework: `backend/dataops_ai/jobs/`; local scheduler: `backend/dataops_ai/api/scheduler/`. See ADR 0006–0008.
