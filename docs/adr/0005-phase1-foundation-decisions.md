# ADR 0005 — Phase 1 foundation decisions

**Status:** Accepted (Phase 1, implementation-time decisions; none reverse an earlier ADR)

## Context
Phase 1 is the first code. `API_SPEC.md` §2 fixed the auth model at a high level (JWT + httpOnly refresh cookie, argon2, three roles + `recovery:execute`). It left open: repository layout, health endpoints, refresh-token reuse handling, CSRF posture for a cookie-authenticated refresh endpoint, login throttling, and how design docs are kept in sync with code. The full frozen contract is `docs/PHASE1_CONTRACT.md`.

## Decisions
1. **Layout.** `backend/dataops_ai/{data_plane,control_plane,intelligence_plane,api}` + `frontend/` + root `docker-compose.yml`. Migrations live in `backend/dataops_ai/data_plane/migrations/` (`SYSTEM_DESIGN.md` §16.1). Python 3.12 + uv; Node 22 + npm.
2. **Health endpoints (new, not in `API_SPEC.md` §4).** Unversioned, unauthenticated, body-free of secrets: `GET /healthz` (liveness, no dependencies touched) and `GET /readyz` (DB reachable and `alembic_version` at code head; `503` otherwise). Kept outside `/api/v1` because they are infrastructure probes, not product API.
3. **Refresh tokens.** Opaque 256-bit random value, SHA-256 hash stored, rotated on every use, chain recorded via `rotated_from_id`. Replaying a *rotated-away* token later than a 10-second grace window is treated as theft: all of that account's active refresh tokens are revoked (`DATA_MODEL.md` §2). **Amended in Phase 1.1:** the first implementation also cascaded on replay of a token revoked by logout and on near-simultaneous refreshes from two tabs sharing one cookie; both are now a plain `401 AUTH_REFRESH_INVALID` (logout is not theft evidence, and during the grace window no token is issued, so the window costs no security). Distinguishing the cases needs no schema change: a rotated token has a child row (`rotated_from_id`), a logged-out one does not. `/readyz` failure status string is fixed as `not_ready`.
4. **CSRF.** Cookie is `SameSite=Strict`, `Path=/api/v1/auth`, and `refresh`/`logout` additionally require a custom header (`X-DataOps-CSRF: 1`), which forces a CORS preflight that only the configured origins pass. Access tokens travel in `Authorization` headers and are not CSRF-exposed.
5. **Authorization source of truth.** Role and scope are read from the `operator_account` row on every request, not trusted from JWT claims, so deactivation/demotion is immediate. `recovery:execute` is only effective for `admin` accounts with the flag set.
6. **Login throttling** is in-memory (per email+IP, 5 failures / 15 min). Limits: it resets on every restart, and on Render Free that includes every sleep/wake cycle and any platform restart, so an attacker who waits for (or causes) a restart gets a fresh budget; it is per-process (invalid with replicas); behind a proxy the "client IP" is only as trustworthy as the forwarded-header configuration (the deployment must trust only Render/Vercel proxy headers, not arbitrary `X-Forwarded-For`). Argon2id cost is the remaining brake. A DB-backed counter is the upgrade path if exposure grows; not built.
7. **Bootstrap.** First admin is created from env (`BOOTSTRAP_ADMIN_*`) idempotently, so `docker compose up` needs only `.env`. This does not contradict "seeded manually": the same account can be created with the `create-operator` CLI.
8. **Drift detection** (`SYSTEM_DESIGN.md` §16.2, built): `tools/drift/check_drift.py` compares the migrated DB to `docs/schema/entities.json` and FastAPI's OpenAPI to `docs/schema/endpoints.json`. Extracts are JSON (no YAML dependency). Phase 1 covers only Phase 1 entities/endpoints and must be extended per phase.
9. **Import boundaries** are enforced twice: `import-linter` (layers, intelligence-only-from-api) and `tools/import_boundaries.py` (AST-based; also simulation↛collectors, public-demo router, AI-plane↛authz/recovery, rejected-dependency list), which works before the packages it guards exist.

## Alternatives considered
Auth cookie `SameSite=Lax` without custom header (weaker, rejected). Trusting JWT role claims (stale authorization for up to 15 min, rejected). Redis-backed rate limiting (new infrastructure, rejected for MVP). YAML front-matter extracts (extra dependency; JSON sufficient).

## Consequences
New endpoints/tables in later phases must update the extracts or CI fails. In-memory throttling resets on restart (acceptable, documented limitation). No claim is made of exactly-once behaviour anywhere in Phase 1.

## Amendment 2026-12-24 — public exposure
`/readyz` requires `X-Readiness-Token` when `READINESS_TOKEN` is set, and is closed (`403`, no
database access) in `prod` without one. `/healthz` is unchanged. Login throttling and a per-client
rate limit key on the socket peer unless `CLIENT_IP_HEADER` names one header the hosting edge
writes; `X-Forwarded-For` is never read. All limits are in memory (single process).
At most two logins are processed at once, and the slot is taken before any database or password
work (argon2 uses 64 MiB per check).
