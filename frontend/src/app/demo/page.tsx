import Link from "next/link";
import { RunHistory, TapeKey } from "@/components/demo/RunHistory";
import { HealthBadge } from "@/components/HealthBadge";
import { SeverityBadge } from "@/components/SeverityBadge";
import { PageHeader, Panel, SimTag } from "@/components/ui";
import { PIPELINE_NAMES, SCENARIOS } from "@/demo/data";
import { fmtSeconds, fmtTime } from "@/lib/format";

// the recorded scenario whose snapshot each pipeline tape shows
const SNAPSHOT = { air_quality: "freshness_sla_breach", market_pulse: "partial_failure_streak" };

export default function DemoPage() {
  return (
    <>
      <PageHeader
        title="Pipeline monitoring"
        lede="DataOps AI watches two independent data pipelines, detects incidents with deterministic rules, gathers cited evidence, and walks a human through an approved recovery."
      >
        <Link className="button" href="/demo/scenarios/pipeline_failure">
          Start the guided walkthrough
        </Link>
      </PageHeader>

      <div className="tapes">
        {Object.entries(SNAPSHOT).map(([pipeline, key]) => {
          const s = SCENARIOS.find((x) => x.key === key)!;
          const success = s.runs.find((r) => r.normalized_status === "succeeded");
          const name = PIPELINE_NAMES[pipeline as keyof typeof PIPELINE_NAMES];
          return (
            <Panel
              key={pipeline}
              label={name}
              title={name}
              aside={
                <span>
                  <HealthBadge health={s.freshness.observed_health} />
                  <SimTag />
                </span>
              }
            >
              <p className="muted">
                Recorded in the scenario{" "}
                <Link href={`/demo/scenarios/${s.key}`}>{s.title}</Link>.
              </p>
              <dl className="facts">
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
                caption={`Recent runs of ${name}`}
              />
            </Panel>
          );
        })}
      </div>
      <TapeKey />

      <section className="card" aria-labelledby="demo-incidents">
        <h2 id="demo-incidents">Failure simulations and their incidents</h2>
        <table className="stack">
          <thead>
            <tr>
              <th scope="col">Severity</th>
              <th scope="col">Scenario</th>
              <th scope="col">Pipeline</th>
              <th scope="col">What happens</th>
            </tr>
          </thead>
          <tbody>
            {SCENARIOS.map((s) => (
              <tr key={s.key}>
                <td>
                  <SeverityBadge severity={s.incident.severity} />
                </td>
                <th scope="row">
                  <Link href={`/demo/scenarios/${s.key}`}>{s.title}</Link>
                </th>
                <td>{PIPELINE_NAMES[s.pipeline]}</td>
                <td>{s.description}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}
