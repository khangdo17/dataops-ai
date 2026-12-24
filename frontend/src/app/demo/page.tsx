import { ChevronRight, Play } from "lucide-react";
import Link from "next/link";
import { RunHistory, TapeKey } from "@/components/demo/RunHistory";
import { HealthBadge } from "@/components/HealthBadge";
import { SeverityBadge } from "@/components/SeverityBadge";
import { PageHeader, SimTag } from "@/components/ui";
import { PIPELINE_NAMES, SCENARIOS } from "@/demo/data";
import { fmtSeconds, fmtTime } from "@/lib/format";

// the recorded scenario whose snapshot each pipeline timeline shows
const SNAPSHOT = { air_quality: "freshness_sla_breach", market_pulse: "partial_failure_streak" };

export default function DemoPage() {
  return (
    <>
      <PageHeader
        title="Pipeline monitoring"
        lede="Deterministic rules detect incidents in two data pipelines. Evidence is cited, and a person approves every recovery step."
      />

      <div className="guide">
        <div>
          <h2>Follow one failure to resolution</h2>
          <p className="muted">
            Eight steps: detection, investigation, a recommendation, your approval, a simulated
            recovery and its validation.
          </p>
        </div>
        <Link className="button" href="/demo/scenarios/pipeline_failure">
          <Play size={14} aria-hidden="true" />
          Start the guided walkthrough
        </Link>
      </div>

      <div className="section-head">
        <h2>Pipelines</h2>
        <TapeKey />
      </div>
      <div className="surface">
        {Object.entries(SNAPSHOT).map(([pipeline, key]) => {
          const s = SCENARIOS.find((x) => x.key === key)!;
          const success = s.runs.find((r) => r.normalized_status === "succeeded");
          const name = PIPELINE_NAMES[pipeline as keyof typeof PIPELINE_NAMES];
          return (
            <section key={pipeline} className="lane" aria-label={name}>
              <div className="lane-head">
                <h3>{name}</h3>
                <HealthBadge health={s.freshness.observed_health} />
                <SimTag />
                <Link className="lane-link" href={`/demo/scenarios/${s.key}`}>
                  Open scenario
                  <ChevronRight size={14} aria-hidden="true" />
                </Link>
              </div>
              <dl className="inline-facts">
                <div>
                  <dt>Schedule</dt>
                  <dd>every {fmtSeconds(s.schedule_seconds)}</dd>
                </div>
                <div>
                  <dt>Last success</dt>
                  <dd>{fmtTime(success?.started_at)}</dd>
                </div>
                <div>
                  <dt>Freshness limit</dt>
                  <dd>{fmtSeconds(s.freshness.freshness_threshold_seconds)}</dd>
                </div>
              </dl>
              <RunHistory
                runs={s.runs}
                until={s.incident.detected_at}
                freshness={s.freshness}
                caption={`Recent runs of ${name}`}
              />
            </section>
          );
        })}
      </div>

      <div className="section-head">
        <h2 id="demo-scenarios">Failure scenarios</h2>
      </div>
      <ul className="surface rows" aria-labelledby="demo-scenarios">
        {SCENARIOS.map((s) => (
          <li key={s.key} className="row">
            <SeverityBadge severity={s.incident.severity} />
            <div className="row-main">
              <Link className="row-link" href={`/demo/scenarios/${s.key}`}>
                {s.title}
              </Link>
              <span className="muted">{s.description}</span>
            </div>
            <span className="row-meta">{PIPELINE_NAMES[s.pipeline]}</span>
            <ChevronRight size={16} aria-hidden="true" />
          </li>
        ))}
      </ul>
    </>
  );
}
