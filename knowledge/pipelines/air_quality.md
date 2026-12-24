# Air Quality Monitoring Platform (pipeline slug: air_quality)

## Purpose and schedule
Ingests district-level air quality and weather for 18 Ho Chi Minh City districts into its own Supabase project. Runs on GitHub Actions at minute 7 of every hour (`cron "7 * * * *"`) with a 15-minute job timeout. GitHub cron timing is best effort, so a run can start late or be skipped.

## Run metadata (table `air_quality_pipeline_runs`)
Each run opens a row with status `running` and updates it at the end. Per-district, per-stage failures are written as a JSON array (`district`, `stage`, `error`) into `error_message`; the run is `partial_success` when at least one district succeeded. Per-source status is tracked for the Google Air Quality source and the Open-Meteo CAMS source. The Google source is optional and is disabled in the shipped workflow, so its absence is not an outage. A district missing from Google falls back to CAMS for that hour and this is documented as not an outage.

## Failure behavior worth knowing
- HTTP calls retry up to 4 attempts on 429/5xx and timeouts; other 4xx fail immediately on purpose, so a quota or key problem cannot become a call storm.
- If the process is killed (out of memory, runner timeout) before the final update, the row can stay at `running` indefinitely: there is no watchdog. DataOps AI marks such a run `stuck` once it is older than the job timeout.
- The pipeline has no freshness alerting of its own; DataOps AI provides it.

## Freshness
Nominal cadence is hourly. DataOps AI's provisional freshness threshold is 7200 seconds (120 minutes).
