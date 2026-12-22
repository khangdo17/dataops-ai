#!/usr/bin/env python3
"""Generates eval/synthetic_history/history.json and eval/retrieval_cases.json (committed output).
All entries are SYNTHETIC (origin=synthetic): invented scenarios for offline evaluation, never real incidents."""
import json
from pathlib import Path

D = Path(__file__).parent
H = [
 ("market_pulse","run_failed","All three sources timed out on one run; the next run succeeded.","Transient network timeout from the GitHub runner reaching all three public APIs at once.","No action beyond confirming the following run succeeded; noted that Market Pulse has no retries."),
 ("market_pulse","run_failed","Run failed with a 503 from the exchange-rate API and crypto API in the same minute.","Upstream provider outage affecting two sources; both recovered within an hour.","Waited for the provider; verified recovery on the next scheduled run."),
 ("air_quality","run_failed","Run failed after every district reported a 429 from the weather API.","Provider quota exhausted; non-retryable 4xx fail fast by design.","Reviewed quota usage with the pipeline owner and reduced request volume."),
 ("air_quality","run_stuck","Run left at running for over an hour; a newer run completed normally.","Runner killed the process before the final status update; no watchdog exists upstream.","Confirmed the newer run succeeded and treated the old row as orphaned."),
 ("air_quality","run_stuck","Run showed running for 40 minutes while the job timeout is 15 minutes.","Process was terminated by the runner timeout before the exception handler ran.","Checked the pipeline workflow logs for the timeout and informed the owner."),
 ("market_pulse","run_partial_streak","Three partial runs in a row; only the VN-Index source failed each time.","Unofficial VN-Index endpoint returned errors persistently while crypto and exchange stayed healthy.","Reported the single failing source to the pipeline owner; other sources unaffected."),
 ("air_quality","run_partial_streak","Repeated partial runs naming the same district failing at the weather stage.","One district's weather request kept failing while the other districts succeeded.","Flagged the district to the owner and checked the batch-to-single fallback behavior."),
 ("air_quality","freshness_sla_breach","No run recorded for nearly four hours although the connector was healthy.","The scheduled workflow did not start; GitHub cron is best effort and the workflow had been disabled after inactivity.","Asked the owner to re-enable the workflow and trigger a manual run."),
 ("market_pulse","freshness_sla_breach","Last success was 100 minutes ago; recent runs were all failed.","Persistent failure of every source kept success from landing, so freshness decayed.","Handled through the failing-run investigation; freshness recovered with the first success."),
 ("market_pulse","schema_drift","A run arrived with the status 'degraded', a value DataOps AI did not know.","The upstream pipeline introduced a new status value without notice.","Recorded the value, kept the runs as unknown, and added it to the mapping review list."),
 ("air_quality","schema_drift","A run reported status 'timeout' and was classified unknown.","Upstream added a timeout status for jobs killed by the runner.","Developer task to extend the status mapping; runs stayed unknown until then."),
 ("air_quality","connector_unavailable","Four consecutive polls failed with connection refused.","The upstream database project was paused for inactivity; the pipeline itself was not examined.","Resumed the upstream project with its owner; the connector recovered on the next poll."),
 ("market_pulse","connector_unavailable","Polls failed with an authentication error after a credential rotation.","The read-only credential in the environment variable was rotated upstream and not updated locally.","Updated the environment variable value; polling recovered. Pipeline health was never in question."),
]
hist = []
for i,(p,t,sym,rc,res) in enumerate(H, 1):
    hist.append({"id": f"SYN-{i:03d}", "origin": "synthetic", "pipeline_slug": p, "incident_type": t,
                 "symptom_summary": sym, "root_cause_summary": rc, "resolution_summary": res,
                 "label": "SYNTHETIC history for offline evaluation, not a real incident"})
(D/"synthetic_history").mkdir(exist_ok=True)
(D/"synthetic_history"/"history.json").write_text(json.dumps(hist, indent=1)+"\n")

# retrieval cases: query text, filters, relevant document paths / synthetic ids; plus irrelevant (no relevant doc, must be rejected)
R = [
 ("all three sources failed and error message mentions timeout", {"pipeline":"market_pulse"}, ["knowledge/runbooks/run_failed.md","SYN-001"]),
 ("run stuck in running state longer than the job timeout", {"pipeline":"air_quality"}, ["knowledge/runbooks/run_stuck.md","SYN-004","SYN-005"]),
 ("consecutive partial runs one source keeps failing", {"pipeline":"market_pulse"}, ["knowledge/runbooks/run_partial_streak.md","SYN-006"]),
 ("no successful run within freshness threshold workflow did not start", {"pipeline":"air_quality"}, ["knowledge/runbooks/freshness_sla_breach.md","SYN-008"]),
 ("unrecognized run status value stored as unknown", {}, ["knowledge/runbooks/schema_drift.md","SYN-010","SYN-011"]),
 ("polls failing connection refused cannot observe pipeline", {}, ["knowledge/runbooks/connector_unavailable.md","SYN-012","SYN-013"]),
 ("what is the Market Pulse schedule and timeout", {"pipeline":"market_pulse"}, ["knowledge/pipelines/market_pulse.md"]),
 ("Air Quality district fallback Google missing is not an outage", {"pipeline":"air_quality"}, ["knowledge/pipelines/air_quality.md"]),
 ("why is evidence thin for Market Pulse errors free text", {"pipeline":"market_pulse"}, ["knowledge/pipelines/market_pulse.md","knowledge/known_limitations.md"]),
 ("vn index only moves during trading hours", {"pipeline":"market_pulse"}, ["knowledge/pipelines/market_pulse.md"]),
 ("quota exhausted 429 weather api all districts", {"pipeline":"air_quality"}, ["SYN-003"]),
 ("credential rotated authentication error poll", {}, ["SYN-013","knowledge/runbooks/connector_unavailable.md"]),
]
IRR = ["how to bake sourdough bread at home", "best hiking trails near Da Lat", "quarterly marketing budget spreadsheet template",
       "react server components migration guide", "recipe for pho broth", "weather forecast tomorrow in Paris"]
cases = [{"id": f"R{i:02d}", "query": q, "filters": f, "relevant": rel, "kind": "relevant"} for i,(q,f,rel) in enumerate(R,1)]
cases += [{"id": f"X{i:02d}", "query": q, "filters": {}, "relevant": [], "kind": "irrelevant"} for i,q in enumerate(IRR,1)]
(D/"retrieval_cases.json").write_text(json.dumps({"k":5,"cases":cases,"label":"SYNTHETIC retrieval benchmark"}, indent=1)+"\n")
print(len(hist),"history,",len(cases),"retrieval cases")
