# Runbook: schema_drift (an unrecognized run status was observed)

## What it means
A run row carried a status value DataOps AI does not know. It is stored as `unknown` (never as failed or succeeded) and raises a drift incident keyed on the unrecognized value. Column-level drift is not detected in this version.

## Diagnostic steps (advisory)
1. Read the raw status value and the run it came from.
2. Check whether the upstream pipeline recently changed its status vocabulary.
3. If the value is legitimate, DataOps AI's status mapping needs a code change (a developer task); until then runs with that status remain `unknown`.
4. Check whether several pipelines or sources are affected.

## What not to conclude
An unknown status is not evidence of failure or success.
