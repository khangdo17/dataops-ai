# Portfolio entry (for khangdo.dev)

Copy into the portfolio by hand; that repository is not modified from here. Publish the demo link
only after the site is live.

- **Title:** DataOps AI
- **One line:** Incident detection, cited investigation and human-approved recovery for data pipelines.
- **Summary:** A read-only observability layer over two independent ingestion pipelines. Deterministic
  rules open incidents, an investigation gathers evidence and must cite it, and recovery is gated by
  explicit human approval enforced in the database. The public demo replays a recorded, simulated
  run end to end.
- **Stack:** Python, FastAPI, PostgreSQL + pgvector, Next.js, TypeScript, Docker, GitHub Actions
- **Highlights:**
  - Idempotent metadata sync with watermarks and per-source results
  - Database-enforced approval gate, audit trail and simulation isolation
  - Retrieval evaluated against frozen thresholds, with the misses published
- **Links:** demo `https://dataops.khangdo.dev/demo`, code `https://github.com/khangdo17/dataops-ai`
- **Image:** `docs/screenshots/demo-dashboard.png`
- **Say honestly:** the demo is recorded synthetic data; the default investigator is rule-based; AI
  quality targets were not met.
