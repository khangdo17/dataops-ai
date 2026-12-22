# Runbook: run_stuck (a run is older than its job timeout and still running)

## What it means
Air Quality writes a `running` row at the start. If the process dies before the final update the row stays `running`. DataOps AI flags it `stuck` when its age exceeds the pipeline's job timeout (15 minutes for Air Quality). Market Pulse does not write `running` rows.

## Diagnostic steps (advisory)
1. Confirm the run's start time and the pipeline's job timeout.
2. Check whether a newer run of the same pipeline already completed (the stuck row may simply be orphaned).
3. Look for signs of an out-of-memory kill or runner timeout in the pipeline's own CI logs (outside DataOps AI).
4. If the upstream row later changes to a terminal status, DataOps AI marks the condition cleared and resolves a stuck-run incident automatically; a later `failed` status is evaluated separately as `run_failed`.

## What not to conclude
No watchdog exists upstream, so `stuck` means "no final update seen", not "the process is still running".
