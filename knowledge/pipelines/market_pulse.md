# Vietnam Market Pulse (pipeline slug: market_pulse)

## Purpose and schedule
Collects cryptocurrency prices, exchange rates and the VN-Index into its own Supabase project. Runs on GitHub Actions every 15 minutes (`*/15 * * * *`) with a 5-minute job timeout and no concurrency group. Sources: `crypto`, `exchange`, `vnindex`.

## Run metadata (table `pipeline_runs`)
One row per run, written once at the end of the run (there is no `running` row). Columns used: `run_at` (captured at run start), `status` (`success`, `partial`, `failed`), `rows_written`, `duration_ms`, `error_msg` (semicolon-joined free text, up to three failures, by convention `"<source>: <message>"`), `sources` (a flat map of three booleans). There is no run correlator id and no per-source detail beyond the boolean, so the reason a source failed can only be read from `error_msg`.

## Failure behavior worth knowing
- No retry or backoff exists in any fetcher; each makes one request with a 15-second timeout and raises on failure.
- Each source is isolated by its own try/except, so one failing source does not stop the others, giving `partial`.
- If logging the run itself fails, the failure is swallowed and the job does not fail, so a missing run row can mean the run happened but could not be logged.
- The VN-Index source is an unofficial public endpoint and only moves during trading hours (09:00-15:00 ICT, weekdays); off-hours runs repeat the previous close.

## Evidence is thinner than Air Quality
`error_msg` is unstructured and `sources` has no error detail, so investigations of this pipeline usually have less evidence and should carry lower confidence.

## Freshness
Nominal cadence 15 minutes. DataOps AI's provisional freshness threshold is 4500 seconds (75 minutes).
