# Runbook: connector_unavailable (DataOps AI cannot observe the pipeline)

## What it means
The metadata sync failed the configured number of consecutive times (default 3). This is an observability problem: it says nothing about whether the pipeline is healthy or broken. While it is open, pipeline-health incidents are suspended and nothing is auto-resolved.

## Diagnostic steps (advisory)
1. Read the last poll error (sanitized) and the failure count.
2. Check the connector configuration reference (an environment variable name; never a secret value) and that the variable is set where the sync runs.
3. Check network reachability and the upstream database project status (outside DataOps AI).
4. Check for credential expiry or rotation with the credential owner.
5. When the sync succeeds again the condition clears; a human resolves the incident.

## What not to conclude
Never state that the pipeline failed because the connector is unavailable.
