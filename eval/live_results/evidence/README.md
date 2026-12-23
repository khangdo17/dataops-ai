# Evidence from live evaluation `live-eval-1` (synthetic data only)

Committed (sanitized, reviewed): `llm_usage_ledger.json`, `eval_runs.json`, `eval_run_items_no_vectors.json`, `gating_diagnostic.{py,json}`, `SHA256SUMS.txt`, and `../live-eval-1.json`.

Local only, gitignored, never commit: `eval_tables.pgdump` (database dump of the evaluation tables) and `paid_embeddings.local.json` (the paid text-embedding-3-small vectors for 96 knowledge-base rows and 54 queries, reusable offline so nothing is paid for twice). Their hashes are in `SHA256SUMS.txt`.

The diagnostic reads `DATABASE_URL` from your environment; no connection string is stored here.
