"use client";

import { useState } from "react";
import { SeverityBadge } from "@/components/SeverityBadge";
import { PIPELINE_NAMES, type Scenario } from "@/demo/data";
import { fmtTime } from "@/lib/format";
import { RunHistory } from "./RunHistory";

const STEPS = [
  "Failure",
  "Detection",
  "Investigation",
  "Recommendation",
  "Approval",
  "Simulated recovery",
  "Validation",
  "Resolved",
];

const EVENT_STEP: Record<string, number> = {
  detected: 1,
  recovery_proposed: 4,
  recovery_approved: 4,
  recovery_executing: 5,
  condition_cleared: 5,
  recovery_validated: 6,
  recovery_failed: 6,
  resolved: 7,
};

/** Replays one recorded run. Buttons only reveal recorded results; nothing is sent anywhere. */
export function Walkthrough({ scenario }: { scenario: Scenario }) {
  const [step, setStep] = useState(0);
  const { incident, investigation, recommendations, action } = scenario;
  const result = investigation.result;
  const next = [
    "Run detection",
    "Investigate",
    "Show recommendation",
    `Approve ${scenario.action_type}`,
    "Run simulated recovery",
    "Validate",
    action.validation_result === "not_applicable" ? "Close as reviewed" : "Resolve incident",
  ][step];

  const events = scenario.timeline.filter((e) => {
    const key = e.event_type === "action_taken" ? e.to_state : e.event_type;
    return (EVENT_STEP[key ?? ""] ?? 7) <= step;
  });
  const audit = scenario.audit.filter((e) => {
    const at = e.detail.validation_result || e.to_status === "validated" ? 6 : null;
    return (at ?? (e.to_status === "executing" ? 5 : 4)) <= step;
  });

  return (
    <>
      <h1>{scenario.title}</h1>
      <p className="muted">
        {PIPELINE_NAMES[scenario.pipeline]} · {scenario.description}
      </p>
      <ol className="stepper" aria-label="Progress">
        {STEPS.map((label, i) => (
          <li
            key={label}
            className={i < step ? "done" : i === step ? "current" : ""}
            aria-current={i === step ? "step" : undefined}
          >
            {label}
          </li>
        ))}
      </ol>
      <div className="actions">
        {next && (
          <button type="button" onClick={() => setStep(step + 1)}>
            {next}
          </button>
        )}
        {step > 0 && (
          <button type="button" className="secondary" onClick={() => setStep(0)}>
            Restart
          </button>
        )}
      </div>

      {step >= 7 && (
        <section className="card" aria-label="Outcome">
          <h2>Resolved by a human</h2>
          <p>
            Final state: <strong>{scenario.final_state}</strong>.
          </p>
        </section>
      )}
      {step >= 6 && (
        <section className="card" aria-label="Validation">
          <h2>Validation</h2>
          <p>
            Verdict: <strong>{action.validation_result}</strong>
          </p>
          <p className="muted">
            {action.validation_result === "not_applicable"
              ? "Watching is not a fix, so nothing is validated. The operator closes the incident with a written reason."
              : "Validation checks the originally affected sources or freshness, not just any green run. It never closes the incident on its own."}
          </p>
        </section>
      )}
      {step >= 5 && (
        <section className="card" aria-label="Execution">
          <h2>Simulated recovery executed</h2>
          <p>
            The executor is <code>{action.executor}</code>, which only writes synthetic rows. For a
            real pipeline DataOps AI records a human attestation and calls nothing.
          </p>
        </section>
      )}
      {step >= 3 && (
        <section className="card" aria-label="Recommendation">
          <h2>Recovery recommendation (advisory)</h2>
          <ul className="plain">
            {recommendations.items.map((r) => (
              <li key={r.action_type}>
                <strong>{r.action_type}</strong>
                {r.action_type === scenario.action_type && " (selected)"}
                <div>{r.rationale}</div>
              </li>
            ))}
          </ul>
          {step >= 4 && (
            <p role="status">
              Approved by a human. Approval and execution are always separate steps.
            </p>
          )}
        </section>
      )}
      {step >= 2 && result && (
        <section className="card" aria-label="Investigation">
          <h2>Investigation</h2>
          <p>
            <span className="badge badge-unknown">Recorded output</span>{" "}
            <span className="muted">
              Produced by the deterministic offline provider, not by a language model. AI quality has
              not been accepted: see the project README.
            </span>
          </p>
          <p>{result.incident_summary}</p>
          <h3>Hypotheses</h3>
          {(result.root_cause_hypotheses ?? []).map((h) => (
            <p key={h.statement}>
              {h.statement}{" "}
              <span className="muted">
                Confidence: {h.confidence_level} (a heuristic, not a probability). Cites{" "}
              </span>
              {h.supporting_evidence_ids.map((id) => (
                <a key={id} className="cite" href={`#ev-${id}`}>
                  {id}
                </a>
              ))}
            </p>
          ))}
          <h3>Missing information</h3>
          <ul>
            {(result.missing_information ?? []).map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
          <h3>Evidence</h3>
          <dl>
            {investigation.evidence.map((e) => (
              <div key={e.id} id={`ev-${e.id}`} className="evidence">
                <dt>
                  {e.id} · {e.type}
                </dt>
                <dd>{e.text}</dd>
              </div>
            ))}
          </dl>
          <h3>Knowledge base</h3>
          {investigation.retrieved.length === 0 ? (
            <p className="muted">No document matched strongly enough, so none is shown.</p>
          ) : (
            <ul>
              {investigation.retrieved.map((r) => (
                <li key={String(r.id)}>
                  {String(r.breadcrumb ?? r.title)} <code>{String(r.source_path)}</code>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {step >= 1 && (
        <section className="card" aria-label="Incident">
          <h2>Incident: {incident.type}</h2>
          <p>
            <SeverityBadge severity={incident.severity} />
            <span className="badge badge-sim">Simulated</span>
          </p>
          <p>{incident.summary}</p>
          <dl>
            <dt>Detected</dt>
            <dd>{fmtTime(incident.detected_at)}</dd>
            {Object.entries(incident.evidence ?? {}).map(([k, v]) => (
              <div key={k} className="contents">
                <dt>{k}</dt>
                <dd>{String(v)}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}
      <section className="card" aria-label="Run history">
        <h2>Run history at detection time</h2>
        <RunHistory runs={scenario.runs} caption="Recorded runs" />
      </section>
      {step >= 1 && (
        <section className="card" aria-label="Audit timeline">
          <h2>Incident and recovery audit timeline</h2>
          <ol className="timeline" aria-label="Incident events">
            {events.map((e) => (
              <li key={e.id}>
                <strong>{e.event_type}</strong> · {e.actor.split(":")[0]} · {fmtTime(e.occurred_at)}
                {e.to_state ? ` · ${e.from_state ?? "new"} → ${e.to_state}` : ""}
              </li>
            ))}
          </ol>
          {audit.length > 0 && (
            <>
              <h3>Recovery audit (append-only)</h3>
              <ol className="timeline" aria-label="Recovery audit">
                {audit.map((e) => (
                  <li key={e.id}>
                    <strong>{e.to_status}</strong> · {e.actor.split(":")[0]} ·{" "}
                    {fmtTime(e.occurred_at)}
                  </li>
                ))}
              </ol>
            </>
          )}
        </section>
      )}
    </>
  );
}
