# Phase 1 progress record (2026-12-21)

Status: implemented, verified locally, **not committed**. Verified by actual runs (see completion report in the session): backend 108 tests passed against Postgres (REQUIRE_DB_TESTS=1); frontend 21 tests passed, lint/typecheck/build clean; tests/ci 16 passed; import-linter 2 contracts kept; drift check 0 mismatches; `docker compose up --build --wait` healthy; live auth/refresh-reuse/CORS/CSRF checks passed.

Not verified: GitHub Actions workflow has never run (only its commands were run locally); Docker image reproducibility (uv image tag unpinned, deps not exact-pinned, uv.lock/package-lock committed); live-stack 403 role matrix (covered by integration tests with a test-only router, no real role-gated endpoint exists in Phase 1); browser-driven UI test; Postgres 16 in CI vs 18 used in the backend's own scratch run (compose/tests run on pg16 here).

Deferred, not passed: collectors, detection, incidents, AI/RAG, recovery, simulation, public demo, and the TEST_STRATEGY invariants that depend on them (simulation isolation, credential CHECK, dedup, public-demo router, recovery validation, connector health, sync idempotency). Only the import-boundary invariant (simulation↛collectors etc.) is executable now.
