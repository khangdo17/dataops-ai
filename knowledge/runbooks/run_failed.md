# Runbook: run_failed (a pipeline run finished with status failed)

## What it means
The latest observed run ended `failed` (Market Pulse: all three sources failed; Air Quality: the run failed outright). It is a pipeline signal, but DataOps AI observed it through metadata only.

## Diagnostic steps (advisory)
1. Read the run's error summary and per-source results; note which sources failed and whether the failure text names a source or district.
2. Compare with the previous runs of the same pipeline: first failure, or repeated?
3. For Air Quality, check whether the error array names the same district or stage repeatedly; for Market Pulse, read `error_msg` per source.
4. Check the upstream provider status for the failing source (outside DataOps AI).
5. Confirm DataOps AI itself can still poll (connector health) so the observation is current.
6. Escalate to the pipeline owner with the run id and error summary if failures repeat.

## What not to conclude
A failed run does not by itself prove the data is stale; check freshness separately. Do not infer a root cause the evidence does not state.
