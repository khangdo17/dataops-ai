# Scheduled collection (external scheduler mode) — operations notes

Design: ADR 0007 (modes), ADR 0009 §7 (shipped disabled), ADR 0006 (free-tier limits). Workflow: `.github/workflows/scheduled-collection.yml`.

## Current state: disabled
- The `schedule:` trigger is commented out. Nothing runs automatically.
- **Manual run** (Actions → "Scheduled collection" → Run workflow) executes only `fixture-rehearsal`: synthetic data, a throwaway Postgres service, no secrets, no network. It is a regression rehearsal of the external-mode path, not collection.
- The `production-collection` job runs only for the `schedule` event **and** when repo variable `PRODUCTION_COLLECTION_ENABLED=true`. It therefore cannot be started manually. `tests/ci/test_workflow_guards.py` fails if any of this is loosened.
- Collection of real data additionally needs `CONNECTOR_MODE=http`, `ALLOW_UPSTREAM_ACCESS=true`, non-placeholder project refs and read-only credentials. None exist or have been requested.

## Enabling (requires the owner's explicit approval; deployment phase)
1. Provision Neon, set repository secrets `DATABASE_URL` (pooled), `DATABASE_URL_DIRECT`, `JWT_SECRET`, `AIR_QUALITY_SUPABASE_KEY`, `MARKET_PULSE_SUPABASE_KEY` (read-only keys only; never `service_role`).
2. `python -m dataops_ai.cli registry set-connector …` with the real project refs; `registry seed` and migrations applied to Neon.
3. Uncomment the `schedule:` block; set variable `PRODUCTION_COLLECTION_ENABLED=true`.
4. Unattended operation: no `environment:` reviewer gate is configured, by owner decision, so scheduled runs never wait for approval. (Protected-environment settings are deferred to deployment approval.)

## GitHub inactivity limitation and manual re-enable
In a **public** repository GitHub automatically disables scheduled workflows after 60 days without repository activity (documented GitHub behavior). There is deliberately **no keep-alive workflow** (owner decision; it would also burn Actions minutes). If collection silently stops:
1. Actions tab → "Scheduled collection" → banner "disabled due to inactivity" → **Enable workflow**; or `gh workflow enable scheduled-collection.yml`.
2. Check the last successful `collect-metadata` timestamp: `GET /api/v1/pipelines/{id}/freshness` will show `connector_health.last_successful_poll_at` ageing; a stopped schedule looks like an unobserved window, i.e. `unknown`, never a pipeline failure.
Ordinary commits and merges count as repository activity.

## Known behavior of GitHub cron
Runs can be delayed or dropped under load; minimum interval 5 minutes; `concurrency` here queues runs instead of cancelling; the database advisory lock additionally prevents overlap. Provisional thresholds assume 30-minute cadence plus delay (Market Pulse 75 min, Air Quality 120 min).
