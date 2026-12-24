# Known limitations of observing the two pipelines (snapshot)

- DataOps AI only reads run metadata, read-only and pull-based. It cannot see the pipelines' logs, code or data tables, and it never changes them.
- The Market Pulse run table has no schema source of truth in its repository; columns are inferred from code. A silent upstream schema change would not be visible from source control.
- Market Pulse run end time is derived as `run_at + duration_ms`; it is not observed.
- Air Quality runs can be left at `running` if the process dies; Market Pulse never writes a `running` row.
- Run metadata is polled every 30 minutes by default, so a run can be seen up to one polling interval late. A missed poll is not a pipeline failure.
- When DataOps AI cannot poll (connector failures, stale polling, never observed) it suspends pipeline-health incidents: no data is not evidence that a pipeline is healthy or broken.
- Detection thresholds (streak of 3 partial runs, 3 failed syncs, freshness 75 and 120 minutes) are provisional and untuned on real history.
- Incident history used by this assistant for similar-incident hints is synthetic unless marked as real.
