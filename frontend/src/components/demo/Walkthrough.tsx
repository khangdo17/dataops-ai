"use client";

import * as Tabs from "@radix-ui/react-tabs";
import { Check, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { SeverityBadge } from "@/components/SeverityBadge";
import { PageHeader, SimTag } from "@/components/ui";
import { PIPELINE_NAMES, type Scenario } from "@/demo/data";
import { fmtTime } from "@/lib/format";
import { actorLabel, isIsoTime, label } from "@/lib/labels";
import { Confidence, EvidenceList, Refs, Section } from "@/components/investigation/parts";
import { RunHistory, TapeKey } from "./RunHistory";
import { STEPS } from "./steps";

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

// which tab shows what a step reveals, and the first step at which each tab has content
const STEP_TAB = ["incident", "incident", "investigation", "recovery", "recovery", "recovery", "recovery", "recovery"];
const TABS = [
  ["incident", "Incident", 1],
  ["investigation", "Investigation", 2],
  ["recovery", "Recovery", 3],
  ["audit", "Audit timeline", 1],
] as const;

/** Replays one recorded run. Buttons only reveal recorded results; nothing is sent anywhere. */
export function Walkthrough({ scenario }: { scenario: Scenario }) {
  const [step, setStep] = useState(0);
  const [tab, setTab] = useState("incident");
  const { incident, investigation, recommendations, action } = scenario;
  const result = investigation.result;
  const next = [
    "Run detection",
    "Investigate",
    "Show recommendation",
    `Approve ${label(scenario.action_type).toLowerCase()}`,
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

  // Bring what a click just revealed into view. Focus stays on the action button, so the
  // keyboard can keep stepping; it only moves when that button is gone (the last step).
  const moved = useRef(false);
  const nextButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!moved.current) return;
    const el = document.getElementById(`walk-${step}`);
    const calm = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    el?.scrollIntoView?.({ behavior: calm ? "auto" : "smooth", block: "nearest" });
    if (step === STEPS.length - 1) el?.focus({ preventScroll: true });
    else if (step === 0) nextButton.current?.focus({ preventScroll: true });
  }, [step]);
  const go = (to: number) => {
    moved.current = true;
    setStep(to);
    setTab(STEP_TAB[to] ?? "incident");
  };

  return (
    <>
      <PageHeader title={scenario.title} lede={`${scenario.description} Pipeline imitated: ${PIPELINE_NAMES[scenario.pipeline]}.`}>
        <span>
          <SeverityBadge severity={incident.severity} />
          <SimTag />
        </span>
      </PageHeader>

      <div className="runbar">
        <ol className="stepper" aria-label="Progress">
          {STEPS.map((label, i) => (
            <li
              key={label}
              className={i < step ? "done" : i === step ? "current" : ""}
              aria-current={i === step ? "step" : undefined}
            >
              {i < step && <Check size={12} aria-hidden="true" />}
              <span>{label}</span>
            </li>
          ))}
        </ol>
        <div className="walk-next">
          <p className="walk-where" aria-live="polite">
            Step {step + 1} of {STEPS.length}: {STEPS[step]}
          </p>
          <div className="walk-buttons">
            {step > 0 && (
              <button type="button" className="ghost" onClick={() => go(0)}>
                <RotateCcw size={14} aria-hidden="true" />
                Restart
              </button>
            )}
            {next && (
              <button ref={nextButton} type="button" onClick={() => go(step + 1)}>
                {next}
              </button>
            )}
          </div>
        </div>
      </div>

      <section id="walk-0" className="card" aria-label="Run history">
        <div className="panel-head">
          <h2>Run history at detection time</h2>
          <TapeKey />
        </div>
        <RunHistory
          runs={scenario.runs}
          until={incident.detected_at}
          freshness={scenario.freshness}
          caption="Recorded runs"
        />
        {incident.type === "connector_unavailable" && (
          <p className="panel-note">
            DataOps AI could not poll this pipeline, so it does not know whether runs happened after
            the last one it saw.
          </p>
        )}
      </section>

      {step === 0 && (
        <p className="empty-box">
          Nothing has been detected yet. Run detection to apply the rules to this run history.
        </p>
      )}

      {step >= 1 && (
        <Tabs.Root value={tab} onValueChange={setTab}>
          <Tabs.List className="tabs-list" aria-label="Incident workspace">
            {TABS.map(([key, label, from]) => (
              <Tabs.Trigger key={key} value={key} disabled={step < from}>
                {label}
              </Tabs.Trigger>
            ))}
          </Tabs.List>

          <Tabs.Content value="incident" forceMount className="tab-panel">
            <section id="walk-1" className="card" aria-label="Incident">
              <h2 title={incident.type}>Incident: {label(incident.type)}</h2>
              <p>{incident.summary}</p>
              <dl>
                <dt>Detected</dt>
                <dd>{fmtTime(incident.detected_at)}</dd>
                {Object.entries(incident.evidence ?? {}).map(([k, v]) => (
                  <div key={k} className="contents">
                    <dt title={k}>{label(k)}</dt>
                    <dd>{isIsoTime(v) ? fmtTime(v) : String(v)}</dd>
                  </div>
                ))}
              </dl>
            </section>
          </Tabs.Content>

          <Tabs.Content value="investigation" forceMount className="tab-panel">
            {step >= 2 && result && (
              <section id="walk-2" className="card" aria-label="Investigation">
                <div className="panel-head">
                  <h2>Investigation</h2>
                  <span className="badge badge-unknown">Rule-based, recorded</span>
                </div>
                <p className="muted prose">
                  Produced by the deterministic offline provider, not by a language model. AI quality
                  has not been accepted: see the project README.
                </p>
                <p className="prose">{result.incident_summary}</p>
                <div className="findings">
                  <Section title="Hypotheses">
                    {(result.root_cause_hypotheses ?? []).map((h) => (
                      <div key={h.statement} className="hypothesis">
                        <p>{h.statement}</p>
                        <Confidence level={h.confidence_level} />
                        <p className="cites">
                          Cites <Refs prefix="ev" ids={h.supporting_evidence_ids} />
                        </p>
                      </div>
                    ))}
                  </Section>
                  <Section title="Supporting evidence">
                    <ul>
                      {(result.supporting_evidence ?? []).map((c) => (
                        <li key={c.claim}>
                          {c.claim} <Refs prefix="ev" ids={c.evidence_ids} />
                        </li>
                      ))}
                    </ul>
                  </Section>
                  <Section title="Missing information">
                    <ul>
                      {(result.missing_information ?? []).map((m) => (
                        <li key={m}>{m}</li>
                      ))}
                    </ul>
                  </Section>
                  <Section title="Diagnostic actions (advisory only)">
                    <ul>
                      {(result.recommended_diagnostic_actions ?? []).map((a) => (
                        <li key={a.action_type}>
                          <strong title={a.action_type}>{label(a.action_type)}</strong>:{" "}
                          {a.description} <Refs prefix="ev" ids={a.evidence_ids} />
                        </li>
                      ))}
                    </ul>
                  </Section>
                </div>
                <Section title="Evidence">
                  <EvidenceList prefix="ev" blocks={investigation.evidence} />
                </Section>
                <Section title="Knowledge base">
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
                </Section>
              </section>
            )}
          </Tabs.Content>

          <Tabs.Content value="recovery" forceMount className="tab-panel">
            <div className="split">
              <div>
                {step >= 3 && (
                  <section id="walk-3" className="card" aria-label="Recommendation">
                    <h2>Recovery recommendation (advisory)</h2>
                    <ul className="plain options">
                      {recommendations.items.map((r) => (
                        <li
                          key={r.action_type}
                          className={r.action_type === scenario.action_type ? "selected" : undefined}
                        >
                          <strong title={r.action_type}>{label(r.action_type)}</strong>
                          {r.action_type === scenario.action_type && " (selected)"}
                          <div className="muted">{r.rationale}</div>
                        </li>
                      ))}
                    </ul>
                    {step >= 4 && (
                      <p id="walk-4" role="status" className="approval">
                        Approved by a human. Approval and execution are always separate steps.
                      </p>
                    )}
                  </section>
                )}
              </div>
              <div>
                {step >= 3 && step < 5 && (
                  <p className="pending">
                    Nothing has run. Execution is a separate step that follows approval.
                  </p>
                )}
                {step >= 7 && (
                  <section id="walk-7" className="card outcome" aria-label="Outcome" tabIndex={-1}>
                    <h2>Resolved by a human</h2>
                    <p>
                      Final state: <strong>{label(scenario.final_state).toLowerCase()}</strong>.
                    </p>
                  </section>
                )}
                {step >= 5 && (
                  <section id="walk-5" className="card" aria-label="Execution">
                    <div className="panel-head">
                      <h2>Simulated recovery executed</h2>
                      <SimTag />
                    </div>
                    <p>
                      The executor is <code>{action.executor}</code>, which only writes synthetic
                      rows. For a real pipeline DataOps AI records a human attestation and calls
                      nothing.
                    </p>
                  </section>
                )}
                {step >= 6 && (
                  <section id="walk-6" className="card" aria-label="Validation">
                    <h2>Validation</h2>
                    <p>
                      Verdict:{" "}
                      <strong title={action.validation_result ?? undefined}>
                        {label(action.validation_result ?? "pending")}
                      </strong>
                    </p>
                    <p className="muted">
                      {action.validation_result === "not_applicable"
                        ? "Watching is not a fix, so nothing is validated. The operator closes the incident with a written reason."
                        : "Validation checks the originally affected sources or freshness, not just any green run. It never closes the incident on its own."}
                    </p>
                  </section>
                )}
              </div>
            </div>
          </Tabs.Content>

          <Tabs.Content value="audit" forceMount className="tab-panel">
            <section className="card" aria-label="Audit timeline">
              <h2>Incident and recovery audit timeline</h2>
              <ol className="timeline" aria-label="Incident events">
                {events.map((e) => (
                  <li key={e.id}>
                    <time dateTime={e.occurred_at}>{fmtTime(e.occurred_at)}</time>
                    <span>
                      <strong title={e.event_type}>{label(e.event_type)}</strong> by{" "}
                      {actorLabel(e.actor).toLowerCase()}
                      {e.to_state
                        ? `, ${label(e.from_state ?? "new")} → ${label(e.to_state)}`
                        : ""}
                    </span>
                  </li>
                ))}
              </ol>
              {audit.length > 0 && (
                <>
                  <h3>Recovery audit (append-only)</h3>
                  <ol className="timeline" aria-label="Recovery audit">
                    {audit.map((e) => (
                      <li key={e.id}>
                        <time dateTime={e.occurred_at}>{fmtTime(e.occurred_at)}</time>
                        <span>
                          <strong title={e.to_status}>{label(e.to_status)}</strong> by{" "}
                          {actorLabel(e.actor).toLowerCase()}
                        </span>
                      </li>
                    ))}
                  </ol>
                </>
              )}
            </section>
          </Tabs.Content>
        </Tabs.Root>
      )}
    </>
  );
}
