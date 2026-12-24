"use client";

import * as Tabs from "@radix-ui/react-tabs";
import { useParams } from "next/navigation";
import { useCallback, useState } from "react";
import { InvestigationPanel } from "@/components/InvestigationPanel";
import { RecoveryPanel } from "@/components/RecoveryPanel";
import { Protected } from "@/components/Protected";
import { AppShell } from "@/components/shell/AppShell";
import { Empty, ErrorNote, Loading, PageHeader, Panel, SimTag } from "@/components/ui";
import { SeverityBadge } from "@/components/SeverityBadge";
import {
  ApiError,
  acknowledgeIncident,
  closeIncident,
  commentIncident,
  fetchIncident,
  fetchTimeline,
  isUnavailableError,
  reopenIncident,
  resolveIncident,
  unacknowledgeIncident,
  type Incident,
  type ResolutionMethod,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtTime } from "@/lib/format";
import { actorLabel, isIsoTime, label } from "@/lib/labels";
import { hasRole } from "@/lib/roles";
import { useApi } from "@/lib/useApi";

function Evidence({ evidence }: { evidence: Incident["evidence"] }) {
  const entries = Object.entries(evidence ?? {});
  if (entries.length === 0) return <Empty>No evidence recorded.</Empty>;
  return (
    <dl>
      {entries.map(([k, v]) => (
        <div key={k}>
          <dt title={k}>{label(k)}</dt>
          {/* Upstream-derived values are untrusted: rendered as text only. */}
          <dd>
            {isIsoTime(v) ? fmtTime(v) : typeof v === "object" ? JSON.stringify(v) : String(v)}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Actions({
  incident,
  onChanged,
}: {
  incident: Incident;
  onChanged: (i: Incident) => void;
}) {
  const { reportUnavailable } = useAuth();
  const allowed = new Set(incident.allowed_actions);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [comment, setComment] = useState("");
  const validated = incident.lifecycle_state === "recovery_validated";
  const [chosen, setMethod] = useState<ResolutionMethod | null>(null);
  const method: ResolutionMethod =
    chosen ??
    (validated
      ? "automated_revalidation"
      : incident.condition_cleared_at
        ? "system_detected_recovery"
        : "manual_override");
  const [reason, setReason] = useState("");

  async function run(fn: () => Promise<Incident>, after?: () => void) {
    setBusy(true);
    setMessage(null);
    try {
      onChanged(await fn());
      after?.();
    } catch (e) {
      if (isUnavailableError(e)) reportUnavailable();
      if (e instanceof ApiError && e.status === 409) {
        // The incident changed under us: show the server's reason and refresh.
        setMessage(e.message);
        try {
          onChanged(await fetchIncident(incident.id));
        } catch {
          /* keep the message; the next navigation reloads */
        }
      } else {
        setMessage(e instanceof ApiError ? e.message : "The action failed.");
      }
    } finally {
      setBusy(false);
    }
  }

  if (allowed.size === 0) return null;
  const id = incident.id;
  return (
    <Panel title="Actions" label="Actions" className="incident-actions">
      {message && (
        <p role="alert" className="error">
          {message}
        </p>
      )}
      {(allowed.has("acknowledge") || allowed.has("unacknowledge")) && (
        <div className="actions">
          {allowed.has("acknowledge") && (
            <button
              type="button"
              className="secondary"
              disabled={busy}
              onClick={() => run(() => acknowledgeIncident(id))}
            >
              Acknowledge
            </button>
          )}
          {allowed.has("unacknowledge") && (
            <button
              type="button"
              className="secondary"
              disabled={busy}
              onClick={() => run(() => unacknowledgeIncident(id))}
            >
              Unacknowledge
            </button>
          )}
        </div>
      )}
      {(allowed.has("resolve") || allowed.has("close_no_action") || allowed.has("reopen")) && (
        <div className="action-group">
          {allowed.has("resolve") && (
            <label>
              Resolution method
              <select value={method} onChange={(e) => setMethod(e.target.value as ResolutionMethod)}>
                {validated && <option value="automated_revalidation">Validated recovery</option>}
                <option value="system_detected_recovery">System-detected recovery</option>
                <option value="manual_override">Manual override</option>
              </select>
            </label>
          )}
          <label>
            Reason (required for manual override)
            <input value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} />
          </label>
          <div className="actions">
            {allowed.has("resolve") && (
              <button
                type="button"
                disabled={busy}
                onClick={() => run(() => resolveIncident(id, method, reason || undefined))}
              >
                Resolve
              </button>
            )}
            {allowed.has("close_no_action") && (
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => run(() => closeIncident(id, reason || undefined))}
              >
                Close (no action)
              </button>
            )}
            {allowed.has("reopen") && (
              <button
                type="button"
                disabled={busy}
                onClick={() => run(() => reopenIncident(id, reason || undefined))}
              >
                Reopen
              </button>
            )}
          </div>
        </div>
      )}
      {allowed.has("comment") && (
        <div className="action-group">
          <label>
            Comment
            <textarea value={comment} maxLength={2000} onChange={(e) => setComment(e.target.value)} />
          </label>
          <button
            type="button"
            disabled={busy || comment.trim() === ""}
            onClick={() => run(() => commentIncident(id, comment.trim()), () => setComment(""))}
          >
            Add comment
          </button>
        </div>
      )}
    </Panel>
  );
}

function Timeline({ id, version }: { id: string; version: number }) {
  const { data, error, loading } = useApi(`timeline:${id}:${version}`, () => fetchTimeline(id));
  return (
    <Panel title="Timeline" label="Timeline">
      {loading && <Loading>Loading timeline…</Loading>}
      {error && <ErrorNote>Could not load the timeline.</ErrorNote>}
      {data && data.items.length === 0 && <Empty>No events recorded.</Empty>}
      {data && data.items.length > 0 && (
        <ol className="events">
          {data.items.map((e) => (
            <li key={e.id}>
              <time className="muted" dateTime={e.occurred_at}>
                {fmtTime(e.occurred_at)}
              </time>
              <div>
                <strong title={e.event_type}>{label(e.event_type)}</strong>{" "}
                <span className="muted" title={e.actor}>
                  by {actorLabel(e.actor).toLowerCase()}
                </span>
                {e.to_state && (
                  <div>
                    {e.from_state ? label(e.from_state) : "New"} → {label(e.to_state)}
                  </div>
                )}
                {e.detail && Object.keys(e.detail).length > 0 && (
                  <details className="technical">
                    <summary>Details</summary>
                    <p className="evidence-text">{JSON.stringify(e.detail)}</p>
                  </details>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

function Detail({ id }: { id: string }) {
  const { user } = useAuth();
  const [version, setVersion] = useState(0);
  const [override, setOverride] = useState<Incident | null>(null);
  const [attempt, setAttempt] = useState(0);
  const loaded = useApi(`incident:${id}:${attempt}`, () => fetchIncident(id));
  const incident = override ?? loaded.data;

  const onChanged = useCallback((i: Incident) => {
    setOverride(i);
    setVersion((v) => v + 1); // refresh the timeline from the server
  }, []);

  const notFound = (loaded.error as { status?: number } | null)?.status === 404;
  return (
    <AppShell
      crumbs={[{ label: "Incidents", href: "/incidents" }, { label: incident ? label(incident.type) : "Incident" }]}
    >
      {loaded.loading && !incident && <Loading>Loading incident…</Loading>}
      {loaded.error && (
        <ErrorNote onRetry={notFound ? undefined : () => setAttempt((n) => n + 1)}>
          {notFound ? "Incident not found." : "Could not load the incident."}
        </ErrorNote>
      )}
      {incident && (
        <>
          <PageHeader title={label(incident.type)} lede={incident.summary} />
          {incident.condition_cleared_at && incident.status !== "resolved" && (
            <p role="note" className="cleared">
              The detector observed this condition clear at{" "}
              {fmtTime(incident.condition_cleared_at)}. The incident is still{" "}
              {label(incident.lifecycle_state).toLowerCase()}; consider resolving it.
            </p>
          )}
          <div className="workspace">
            <section className="card workspace-state" aria-label="Current state">
              <p className="state-line">
                <SeverityBadge severity={incident.severity} />
                <span className="badge" title={incident.lifecycle_state}>
                  {label(incident.lifecycle_state)}
                  {incident.status === "acknowledged" ? " (acknowledged)" : ""}
                </span>
                {incident.is_simulated && <SimTag />}
              </p>
              <dl>
                <dt>Pipeline</dt>
                <dd>{incident.pipeline_slug ?? incident.pipeline_id}</dd>
                <dt>Detected</dt>
                <dd>{fmtTime(incident.detected_at)}</dd>
                <dt>Resolved</dt>
                <dd>{fmtTime(incident.resolved_at)}</dd>
              </dl>
            </section>
            <Tabs.Root defaultValue="summary" className="workspace-main">
              <Tabs.List className="tabs-list" aria-label="Incident workspace">
                <Tabs.Trigger value="summary">Summary</Tabs.Trigger>
                <Tabs.Trigger value="investigation">Investigation</Tabs.Trigger>
                <Tabs.Trigger value="recovery">Recovery</Tabs.Trigger>
                <Tabs.Trigger value="timeline">Audit timeline</Tabs.Trigger>
              </Tabs.List>
              <Tabs.Content value="summary" forceMount className="tab-panel">
                <Panel title="Evidence" label="Evidence">
                  <Evidence evidence={incident.evidence} />
                  <details className="technical">
                    <summary>Technical details</summary>
                    <dl>
                      <dt>Incident id</dt>
                      <dd>{incident.id}</dd>
                      <dt>Type</dt>
                      <dd>{incident.type}</dd>
                      <dt>Lifecycle state</dt>
                      <dd>{incident.lifecycle_state}</dd>
                      <dt>Raw evidence</dt>
                      <dd>{JSON.stringify(incident.evidence)}</dd>
                    </dl>
                  </details>
                </Panel>
              </Tabs.Content>
              <Tabs.Content value="investigation" forceMount className="tab-panel">
                <InvestigationPanel incidentId={id} />
              </Tabs.Content>
              <Tabs.Content value="recovery" forceMount className="tab-panel">
                <RecoveryPanel
                  key={`rec:${incident.lifecycle_state}`}
                  incidentId={id}
                  simulated={incident.is_simulated === true}
                  onChanged={async () => onChanged(await fetchIncident(id))}
                />
              </Tabs.Content>
              <Tabs.Content value="timeline" forceMount className="tab-panel">
                <Timeline id={id} version={version} />
              </Tabs.Content>
            </Tabs.Root>
            {hasRole(user, "operator") && (
              <div className="workspace-actions">
                <Actions
                  key={`act:${incident.lifecycle_state}`}
                  incident={incident}
                  onChanged={onChanged}
                />
              </div>
            )}
          </div>
        </>
      )}
    </AppShell>
  );
}

export default function IncidentDetailPage() {
  const params = useParams<{ id: string }>();
  return <Protected>{params?.id ? <Detail id={params.id} /> : null}</Protected>;
}
