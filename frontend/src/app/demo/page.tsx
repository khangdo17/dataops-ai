import Link from "next/link";
import { RunHistory } from "@/components/demo/RunHistory";
import { HealthBadge } from "@/components/HealthBadge";
import { SeverityBadge } from "@/components/SeverityBadge";
import { PIPELINE_NAMES, SCENARIOS } from "@/demo/data";
import { fmtSeconds, fmtTime } from "@/lib/format";

// the recorded scenario whose snapshot each pipeline card shows
const SNAPSHOT = { air_quality: "pipeline_failure", market_pulse: "partial_failure_streak" };

export default function DemoPage() {
  return (
    <>
      <h1>Pipeline monitoring</h1>
      <p className="muted">
        DataOps AI watches two independent data pipelines, detects incidents with deterministic
        rules, gathers cited evidence, and walks a human through an approved recovery.
      </p>
      <p>
        <Link className="button" href="/demo/scenarios/pipeline_failure">
          Start the guided walkthrough
        </Link>
      </p>

      <div className="grid">
        {Object.entries(SNAPSHOT).map(([pipeline, key]) => {
          const s = SCENARIOS.find((x) => x.key === key)!;
          const success = s.runs.find((r) => r.normalized_status === "succeeded");
          const name = PIPELINE_NAMES[pipeline as keyof typeof PIPELINE_NAMES];
          return (
            <section key={pipeline} className="card" aria-label={name}>
              <h2>{name}</h2>
              <p>
                <HealthBadge health={s.freshness.observed_health} />
                <span className="badge badge-sim">Simulated</span>
              </p>
              <dl>
                <dt>Schedule</dt>
                <dd>every {fmtSeconds(s.schedule_seconds)}</dd>
                <dt>Last success</dt>
                <dd>{fmtTime(success?.started_at)}</dd>
                <dt>Freshness limit</dt>
                <dd>{fmtSeconds(s.freshness.freshness_threshold_seconds)}</dd>
              </dl>
              <h3>Run history</h3>
              <RunHistory runs={s.runs} caption={`Recent runs of ${name}`} />
            </section>
          );
        })}
      </div>

      <section className="card" aria-labelledby="demo-incidents">
        <h2 id="demo-incidents">Failure simulations and their incidents</h2>
        <div className="scroll">
          <table>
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
        </div>
      </section>
    </>
  );
}
