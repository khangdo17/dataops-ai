# Runbook: run_partial_streak (consecutive partial runs)

## What it means
At least the configured number of consecutive runs (default 3) ended `partial`. A `succeeded`, `failed`, `unknown` or `stuck` run ends the streak; a `running` run is ignored. Partial means some sources or districts failed while others succeeded.

## Diagnostic steps (advisory)
1. List the runs in the streak and the failing source or district in each.
2. Is the same source failing every time? A single persistent failing source (for example the VN-Index endpoint) points at that source, not the whole pipeline.
3. For Air Quality a missing Google district is a documented fallback to CAMS, not an outage.
4. Compare with the pipeline's source status history for when the first partial run happened.
5. Contact the pipeline owner if one source has failed for the whole streak.

## What not to conclude
Partial runs are not failed runs. Do not report data loss unless the evidence shows rows not written.
