# Runbook: freshness_sla_breach (no successful run within the freshness threshold)

## What it means
The newest `succeeded` run ended longer ago than the pipeline's freshness threshold (Market Pulse 75 minutes, Air Quality 120 minutes by default). Only observable data is used: when DataOps AI cannot poll, this incident is not evaluated.

## Diagnostic steps (advisory)
1. Compare the last success time with the pipeline's declared schedule (15 minutes Market Pulse, hourly Air Quality).
2. Inspect runs since the last success: failures, partials, stuck rows, or no rows at all.
3. No runs at all can mean GitHub Actions did not start the workflow (cron is best effort) or the pipeline's workflow is disabled; both are outside DataOps AI.
4. Check the freshness of DataOps AI's own polling (connector health) to rule out an observation gap.
5. Escalate to the pipeline owner if no run has happened for several scheduled intervals.

## What not to conclude
Static demo or fixture data is always old; staleness there is expected.
