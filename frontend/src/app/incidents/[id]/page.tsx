"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useState } from "react";
import { InvestigationPanel } from "@/components/InvestigationPanel";
import { NavBar } from "@/components/NavBar";
import { RecoveryPanel } from "@/components/RecoveryPanel";
import { Protected } from "@/components/Protected";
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
import { hasRole } from "@/lib/roles";
import { useApi } from "@/lib/useApi";

function Evidence({ evidence }: { evidence: Incident["evidence"] }) {
  const entries = Object.entries(evidence ?? {});
  if (entries.length === 0) return <p className="muted">No evidence recorded.</p>;
  return (
    <dl>
      {entries.map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          {/* Upstream-derived values are untrusted: rendered as text only. */}
          <dd>{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>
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
    <section className="card" aria-labelledby="act-title">
      <h2 id="act-title">Actions</h2>
      {message && (
        <p role="alert" className="error">
          {message}
        </p>
      )}
      <div className="actions">
        {allowed.has("acknowledge") && (
          <button type="button" disabled={busy} onClick={() => run(() => acknowledgeIncident(id))}>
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
      {allowed.has("resolve") && (
        <div>
          <h3>Resolve</h3>
          <label>
            Resolution method
            <select value={method} onChange={(e) => setMethod(e.target.value as ResolutionMethod)}>
              {validated && <option value="automated_revalidation">Validated recovery</option>}
              <option value="system_detected_recovery">System-detected recovery</option>
              <option value="manual_override">Manual override</option>
            </select>
          </label>
          <button
            type="button"
            disabled={busy}
            onClick={() => run(() => resolveIncident(id, method, reason || undefined))}
          >
            Resolve
          </button>
        </div>
      )}
      {(allowed.has("resolve") || allowed.has("close_no_action") || allowed.has("reopen")) && (
        <label>
          Reason (required for manual override)
          <input value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} />
        </label>
      )}
      {allowed.has("comment") && (
        <div>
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
    </section>
  );
}

function Timeline({ id, version }: { id: string; version: number }) {
  const { data, error, loading } = useApi(`timeline:${id}:${version}`, () => fetchTimeline(id));
  return (
    <section className="card" aria-labelledby="tl-title">
      <h2 id="tl-title">Timeline</h2>
      {loading && <p className="muted">Loading timeline…</p>}
      {error && (
        <p role="alert" className="error">
          Could not load the timeline.
        </p>
      )}
      {data && (
        <ol>
          {data.items.map((e) => (
            <li key={e.id}>
              <strong>{e.event_type}</strong> · {e.actor} · {fmtTime(e.occurred_at)}
              {e.to_state ? ` · ${e.from_state ?? "—"} → ${e.to_state}` : ""}
              {e.detail && Object.keys(e.detail).length > 0 && (
                <div className="muted">{JSON.stringify(e.detail)}</div>
              )}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function Detail({ id }: { id: string }) {
  const { user } = useAuth();
  const [version, setVersion] = useState(0);
  const [override, setOverride] = useState<Incident | null>(null);
  const loaded = useApi(`incident:${id}`, () => fetchIncident(id));
  const incident = override ?? loaded.data;

  const onChanged = useCallback((i: Incident) => {
    setOverride(i);
    setVersion((v) => v + 1); // refresh the timeline from the server
  }, []);

  const notFound = (loaded.error as { status?: number } | null)?.status === 404;
  return (
    <main className="wide">
      <NavBar />
      <p>
        <Link href="/incidents">← All incidents</Link>
      </p>
      {loaded.loading && !incident && <p role="status" className="muted">Loading incident…</p>}
      {loaded.error && (
        <p role="alert" className="error">
          {notFound ? "Incident not found." : "Could not load the incident."}
        </p>
      )}
      {incident && (
        <>
          <section className="card" aria-labelledby="inc-title">
            <h1 id="inc-title">{incident.type}</h1>
            <p>
              <SeverityBadge severity={incident.severity} /> · {incident.lifecycle_state}
              {incident.is_simulated && <span className="badge badge-sim">Simulated</span>}
              {incident.status === "acknowledged" ? " (acknowledged)" : ""}
            </p>
            <p>{incident.summary}</p>
            {incident.condition_cleared_at && incident.status !== "resolved" && (
              <p role="note" className="muted">
                The detector observed this condition clear at {fmtTime(incident.condition_cleared_at)}.
                The incident is still {incident.lifecycle_state}; consider resolving it.
              </p>
            )}
            <dl>
              <dt>Pipeline</dt>
              <dd>{incident.pipeline_slug ?? incident.pipeline_id}</dd>
              <dt>Detected</dt>
              <dd>{fmtTime(incident.detected_at)}</dd>
              <dt>Resolved</dt>
              <dd>{fmtTime(incident.resolved_at)}</dd>
            </dl>
            <h2>Evidence</h2>
            <Evidence evidence={incident.evidence} />
          </section>
          {hasRole(user, "operator") && <Actions key={`act:${incident.lifecycle_state}`} incident={incident} onChanged={onChanged} />}
          <InvestigationPanel incidentId={id} />
          <RecoveryPanel
            key={`rec:${incident.lifecycle_state}`}
            incidentId={id}
            simulated={incident.is_simulated === true}
            onChanged={async () => onChanged(await fetchIncident(id))}
          />
          <Timeline id={id} version={version} />
        </>
      )}
    </main>
  );
}

export default function IncidentDetailPage() {
  const params = useParams<{ id: string }>();
  return <Protected>{params?.id ? <Detail id={params.id} /> : null}</Protected>;
}
