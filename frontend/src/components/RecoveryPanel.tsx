"use client";

import { useState } from "react";
import {
  ApiError,
  fetchAudit,
  fetchRecommendations,
  fetchRecoveryActions,
  isUnavailableError,
  proposeRecovery,
  recoveryStep,
  type RecoveryAction,
} from "@/lib/api";
import { ErrorNote, Loading, Panel, SimTag } from "@/components/ui";
import { actorLabel, label } from "@/lib/labels";
import { useAuth } from "@/lib/auth";
import { fmtTime } from "@/lib/format";
import { canExecuteRecovery, hasRole } from "@/lib/roles";
import { useApi } from "@/lib/useApi";

function Audit({ actionId, version }: { actionId: string; version: number }) {
  const { data } = useApi(`audit:${actionId}:${version}`, () => fetchAudit(actionId));
  if (!Array.isArray(data)) return null;
  return (
    <ol className="timeline" aria-label="Recovery audit trail">
      {data.map((e) => (
        <li key={e.id}>
          <time dateTime={e.occurred_at}>{fmtTime(e.occurred_at)}</time>
          <span>
            <strong title={e.to_status}>{label(e.to_status)}</strong>{" "}
            <span title={e.actor}>by {actorLabel(e.actor).toLowerCase()}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}

const STATUS_BADGE: Record<string, string> = {
  validated: "badge-healthy",
  failed: "badge-failed",
  rejected: "badge-unknown",
};

/** What the action is waiting for, in words. */
function nextStep(a: RecoveryAction): string | null {
  if (a.validation_result === "not_applicable") return "Nothing to validate for this action.";
  if (a.status === "proposed") return "Waiting for a human to approve or reject. Nothing has run.";
  if (a.status === "approved") return "Approved. Nothing has run yet.";
  if (a.status === "executing") return "Executed. Waiting for validation.";
  return null;
}

const STAGES = ["Recommendation", "Approval", "Execution", "Validation", "Audit"];

/** Where the newest action stands, and what may happen next. */
function progress(latest: RecoveryAction | undefined): { at: number; now: string; next: string } {
  switch (latest?.status) {
    case "proposed":
      return { at: 1, now: "Waiting for approval", next: "An operator approves or rejects it." };
    case "approved":
      return {
        at: 2,
        now: "Approved, not yet run",
        next: "An authorised admin runs it, or an operator rejects it.",
      };
    case "executing":
      return { at: 3, now: "Executed, not yet validated", next: "An operator validates the result." };
    case "validated":
      return {
        at: 4,
        now: latest.validation_result === "not_applicable" ? "Reviewed" : "Recovery validated",
        next: "Review the audit trail, then resolve the incident from Actions.",
      };
    case "failed":
      return { at: 4, now: "Recovery failed", next: "Review the audit trail and propose again." };
    case "rejected":
      return { at: 0, now: "Last proposal rejected", next: "An operator may propose another." };
    default:
      return { at: 0, now: "Nothing proposed", next: "An operator proposes a recommended action." };
  }
}

function Flow({ latest }: { latest: RecoveryAction | undefined }) {
  const p = progress(latest);
  return (
    <div className="flow">
      <ol aria-label="Recovery progress">
        {STAGES.map((stage, i) => (
          <li
            key={stage}
            className={i < p.at ? "done" : i === p.at ? "current" : ""}
            aria-current={i === p.at ? "step" : undefined}
          >
            {stage}
          </li>
        ))}
      </ol>
      <p>
        <strong>{p.now}.</strong> Next: {p.next}
      </p>
    </div>
  );
}

/** Every step is a separate click; the server re-checks role, scope and state each time. */
export function RecoveryPanel({
  incidentId,
  simulated,
  onChanged,
}: {
  incidentId: string;
  simulated: boolean;
  onChanged: () => Promise<void> | void;
}) {
  const { user, reportUnavailable } = useAuth();
  const [version, setVersion] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [outcome, setOutcome] = useState<"recover" | "fail">("recover");
  const recs = useApi(`recs:${incidentId}:${version}`, () => fetchRecommendations(incidentId));
  const actions = useApi(`actions:${incidentId}:${version}`, () =>
    fetchRecoveryActions(incidentId),
  );
  const operator = hasRole(user, "operator");

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setMessage(null);
    try {
      await fn();
      setNote("");
      await onChanged();
    } catch (e) {
      if (isUnavailableError(e)) reportUnavailable();
      setMessage(e instanceof ApiError ? e.message : "The action failed.");
    } finally {
      setVersion((v) => v + 1);
      setBusy(false);
    }
  }

  const step = (a: RecoveryAction, name: Parameters<typeof recoveryStep>[1], body = {}) =>
    run(() => recoveryStep(a.id, name, body));
  const items = recs.data?.items ?? [];
  const history = Array.isArray(actions.data) ? actions.data : [];

  return (
    <Panel title="Recovery" label="Recovery" aside={simulated ? <SimTag /> : undefined}>
      <p className="muted">
        Advisory only. DataOps AI never calls the pipeline: a human approves, executes and
        validates each step{simulated ? ", and here every effect is simulated" : ""}.
      </p>
      {!actions.loading && !actions.error && <Flow latest={history[0]} />}
      {!operator && <p className="muted">Your role can view recovery but not change it.</p>}
      {operator && recs.data && !recs.data.can_propose && (
        <p className="muted">New proposals are not available in the incident&apos;s current state.</p>
      )}
      {recs.error && <ErrorNote>Could not load recommendations.</ErrorNote>}
      {actions.error && <ErrorNote>Could not load recovery actions.</ErrorNote>}
      {(recs.loading || actions.loading) && <Loading>Loading recovery…</Loading>}
      {message && (
        <p role="alert" className="error">
          {message}
        </p>
      )}
      {items.length > 0 && (
        <>
          <h3>Recommended actions</h3>
          {simulated && operator && recs.data?.can_propose && (
            <label>
              Simulated outcome
              <select value={outcome} onChange={(e) => setOutcome(e.target.value as "recover")}>
                <option value="recover">The retry succeeds</option>
                <option value="fail">The retry fails again</option>
              </select>
            </label>
          )}
          <ul className="plain recommendations">
            {items.map((r) => (
              <li key={r.action_type}>
                <strong title={r.action_type}>{label(r.action_type)}</strong>
                <div>{r.rationale}</div>
                {r.copyable_command && <code>{r.copyable_command}</code>}
                {operator && recs.data?.can_propose && (
                  <button
                    type="button"
                    className="secondary"
                    disabled={busy}
                    onClick={() =>
                      run(() =>
                        proposeRecovery(incidentId, {
                          action_type: r.action_type,
                          ...(simulated ? { simulated_outcome: outcome } : {}),
                        }),
                      )
                    }
                  >
                    Propose {label(r.action_type).toLowerCase()}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      {history.length === 0 && !actions.loading && !actions.error && (
        <p className="muted">No recovery proposed.</p>
      )}
      {history.map((a) => (
        <article key={a.id} className="recovery-action">
          <h3 title={a.action_type}>
            {label(a.action_type)} <span className={`badge ${STATUS_BADGE[a.status] ?? "badge-sev-info"}`}>{label(a.status)}</span>
          </h3>
          <p className="muted">
            Proposed {fmtTime(a.proposed_at)}
            {a.affected_source_keys.length > 0 &&
              `, checks sources: ${a.affected_source_keys.join(", ")}`}
            {a.validation_result && `, validation: ${label(a.validation_result).toLowerCase()}`}
          </p>
          {nextStep(a) && <p>{nextStep(a)}</p>}
          {operator && ["proposed", "approved", "executing"].includes(a.status) && (
            <>
              {a.status !== "executing" && (
                <label>
                  {a.status === "approved"
                    ? "What did you do? (required for a real retry)"
                    : "Reason (required to reject)"}
                  <input value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} />
                </label>
              )}
              <div className="actions">
                {a.status === "proposed" && (
                  <button type="button" disabled={busy} onClick={() => step(a, "approve")}>
                    Approve
                  </button>
                )}
                {a.status === "approved" && canExecuteRecovery(user) && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => step(a, "execute", note ? { attestation: note } : {})}
                  >
                    {a.is_simulated ? "Run simulated recovery" : "Record execution"}
                  </button>
                )}
                {a.status !== "executing" && (
                  <button
                    type="button"
                    className="secondary"
                    disabled={busy || note.trim() === ""}
                    onClick={() => step(a, "reject", { reason: note.trim() })}
                  >
                    Reject
                  </button>
                )}
                {a.status === "executing" && (
                  <button type="button" disabled={busy} onClick={() => step(a, "validate")}>
                    Validate
                  </button>
                )}
              </div>
              {a.status !== "executing" && note.trim() === "" && (
                <p className="muted">Enter a reason to enable Reject.</p>
              )}
              {a.status === "approved" && !canExecuteRecovery(user) && (
                <p className="muted">Executing needs an admin with the recovery:execute scope.</p>
              )}
            </>
          )}
          <Audit actionId={a.id} version={version} />
        </article>
      ))}
    </Panel>
  );
}
