"use client";

import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  fetchIntelligenceStatus,
  fetchInvestigation,
  fetchInvestigations,
  isUnavailableError,
  startInvestigation,
  type IntelligenceStatus,
  type Investigation,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtTime } from "@/lib/format";
import { hasRole } from "@/lib/roles";
import { useApi } from "@/lib/useApi";

// Every string below comes from a model or from upstream data: it is rendered as React
// text children only (never as HTML), so markup-looking content stays inert.

const ACTIVE = new Set(["pending", "running"]);

function money(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `$${v.toFixed(4)}`;
}

export function statusLine(s: IntelligenceStatus): string {
  if (!s.enabled) return "AI investigation is disabled on this deployment.";
  if (s.provider === "offline") {
    return "Offline rule-based provider: deterministic, not an AI model. No spend.";
  }
  if (!s.live_ready) return `Live AI provider is not ready: ${s.reasons.join(", ") || "unknown"}.`;
  return `Live AI provider (${s.models.investigation}). Remaining budget today ${money(
    s.remaining.day,
  )}, this month ${money(s.remaining.month)}.`;
}

function Ids({ ids }: { ids: string[] }) {
  return ids.length ? <span className="muted"> [{ids.join(", ")}]</span> : null;
}

function Result({ inv }: { inv: Investigation }) {
  const r = inv.result;
  const cited = new Set<string>();
  r?.root_cause_hypotheses?.forEach((h) => h.supporting_evidence_ids.forEach((i) => cited.add(i)));
  r?.supporting_evidence?.forEach((c) => c.evidence_ids.forEach((i) => cited.add(i)));
  r?.contradicting_evidence?.forEach((c) => c.evidence_ids.forEach((i) => cited.add(i)));
  r?.recommended_diagnostic_actions?.forEach((a) => a.evidence_ids.forEach((i) => cited.add(i)));
  return (
    <div>
      <p>
        <span className="badge" data-testid="provider-badge">
          {inv.provider === "offline" ? "offline rule-based (not AI)" : (inv.provider ?? "unknown")}
        </span>{" "}
        {inv.is_simulated && <span className="badge">simulated</span>}{" "}
        {inv.outcome === "degraded" && <span className="badge">degraded</span>}{" "}
        {inv.outcome === "insufficient_evidence" && <span className="badge">insufficient evidence</span>}
      </p>
      {inv.outcome === "insufficient_evidence" && (
        <p role="note">
          There was not enough evidence to propose a root cause. No model was called.
        </p>
      )}
      {inv.outcome === "degraded" && (
        <p role="note">
          The output could not be fully validated; treat it with extra caution (confidence forced
          to low).
        </p>
      )}
      {r?.incident_summary && <p>{r.incident_summary}</p>}
      {r?.scope && <p className="muted">Scope: {r.scope}</p>}
      {inv.confidence_level && (
        <p className="muted">
          Overall confidence: {inv.confidence_level} ({inv.confidence_note})
        </p>
      )}
      {(r?.root_cause_hypotheses?.length ?? 0) > 0 && (
        <>
          <h4>Hypotheses</h4>
          <ol>
            {r!.root_cause_hypotheses!.map((h, i) => (
              <li key={i}>
                {h.statement}
                <div className="muted">
                  confidence: {h.confidence_level} (heuristic)
                  {h.confidence_basis ? ` · ${h.confidence_basis}` : ""}
                  <Ids ids={h.supporting_evidence_ids} />
                </div>
              </li>
            ))}
          </ol>
        </>
      )}
      {(r?.supporting_evidence?.length ?? 0) > 0 && (
        <>
          <h4>Supporting evidence</h4>
          <ul>
            {r!.supporting_evidence!.map((c, i) => (
              <li key={i}>
                {c.claim}
                <Ids ids={c.evidence_ids} />
              </li>
            ))}
          </ul>
        </>
      )}
      {(r?.contradicting_evidence?.length ?? 0) > 0 && (
        <>
          <h4>Contradicting evidence</h4>
          <ul>
            {r!.contradicting_evidence!.map((c, i) => (
              <li key={i}>
                {c.claim}
                <Ids ids={c.evidence_ids} />
              </li>
            ))}
          </ul>
        </>
      )}
      {(r?.missing_information?.length ?? 0) > 0 && (
        <>
          <h4>Missing information</h4>
          <ul>
            {r!.missing_information!.map((m, i) => (
              <li key={i}>{m}</li>
            ))}
          </ul>
        </>
      )}
      {(r?.recommended_diagnostic_actions?.length ?? 0) > 0 && (
        <>
          <h4>Diagnostic actions (advisory only)</h4>
          <ul>
            {r!.recommended_diagnostic_actions!.map((a, i) => (
              <li key={i}>
                <strong>{a.action_type}</strong>: {a.description}
                {a.rationale ? ` — ${a.rationale}` : ""}
                <Ids ids={a.evidence_ids} />
              </li>
            ))}
          </ul>
        </>
      )}
      {inv.evidence.length > 0 && (
        <>
          <h4>Evidence cited</h4>
          <ul>
            {inv.evidence
              .filter((e) => cited.has(e.id))
              .map((e) => (
                <li key={e.id}>
                  <strong>{e.id}</strong> · {e.type ?? "evidence"}
                  {e.source_ref ? ` · ${e.source_ref.table ?? "?"}:${e.source_ref.id ?? "?"}` : ""}
                  {e.origin === "synthetic" && <span className="badge"> synthetic</span>}
                  {e.text && <div className="muted">{e.text}</div>}
                </li>
              ))}
          </ul>
        </>
      )}
      <p className="muted" data-testid="usage-line">
        {inv.usage
          ? `Tokens in/out: ${inv.usage.input_tokens ?? 0}/${inv.usage.output_tokens ?? 0} · cost ${money(
              inv.usage.cost_usd,
            )} (${inv.usage.cost_basis})`
          : "No usage recorded."}
        {inv.latency_ms !== null ? ` · ${inv.latency_ms} ms` : ""}
        {inv.model ? ` · model ${inv.model}` : ""}
      </p>
    </div>
  );
}

function View({ inv }: { inv: Investigation }) {
  if (ACTIVE.has(inv.status)) {
    return (
      <p role="status" data-testid="inv-active">
        Investigation {inv.status}…
      </p>
    );
  }
  if (inv.status === "failed") {
    return (
      <p role="alert" className="error">
        Investigation failed: {inv.error_code ?? "UNKNOWN"}
        {inv.error_detail ? ` — ${inv.error_detail}` : ""}
      </p>
    );
  }
  return <Result inv={inv} />;
}

export function InvestigationPanel({
  incidentId,
  pollMs = 2000,
}: {
  incidentId: string;
  pollMs?: number;
}) {
  const { user, reportUnavailable } = useAuth();
  const status = useApi(`intel-status`, fetchIntelligenceStatus);
  const history = useApi(`inv-list:${incidentId}`, () => fetchInvestigations(incidentId));
  const [current, setCurrent] = useState<Investigation | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const items = history.data?.items;
  const shown = current ?? items?.[0] ?? null;
  const activeId = shown && ACTIVE.has(shown.status) ? shown.id : null;

  // Poll only while the shown investigation is pending/running.
  useEffect(() => {
    if (!activeId) return;
    const t = setTimeout(() => {
      fetchInvestigation(activeId).then(
        (inv) => setCurrent(inv),
        (e: unknown) => {
          if (isUnavailableError(e)) reportUnavailable();
        },
      );
    }, pollMs);
    return () => clearTimeout(t);
  }, [activeId, shown?.status, current, pollMs, reportUnavailable]);

  const start = useCallback(async () => {
    setBusy(true);
    setNotice(null);
    try {
      const res = await startInvestigation(incidentId);
      setCurrent(res.investigation);
      if (res.cached) setNotice("Returned a cached identical investigation (no new model call).");
      else if (!res.created) setNotice("An investigation is already in progress for this incident.");
    } catch (e) {
      if (isUnavailableError(e)) reportUnavailable();
      setNotice(e instanceof ApiError ? e.message : "Could not start the investigation.");
    } finally {
      setBusy(false);
    }
  }, [incidentId, reportUnavailable]);

  const s = status.data;
  const canStart = hasRole(user, "operator");
  const blocked = !s || !s.enabled || (s.provider !== "offline" && !s.live_ready);
  const reason = !s
    ? "status unavailable"
    : !s.enabled
      ? "AI investigation is disabled"
      : s.provider !== "offline" && !s.live_ready
        ? s.reasons.join(", ") || "live provider not ready"
        : null;
  const earlier = (items ?? []).filter((i) => i.id !== shown?.id);

  return (
    <section className="card" aria-labelledby="inv-title">
      <h2 id="inv-title">Investigation</h2>
      {status.loading && <p className="muted">Loading AI status…</p>}
      {status.error && (
        <p role="alert" className="error">
          Could not load AI status.
        </p>
      )}
      {s && (
        <p className="muted" data-testid="intel-status">
          {statusLine(s)}
        </p>
      )}
      {canStart && (
        <p>
          <button type="button" disabled={busy || blocked || !!activeId} onClick={start}>
            Investigate
          </button>
          {blocked && reason && <span className="muted"> Unavailable: {reason}</span>}
        </p>
      )}
      {notice && <p role="note">{notice}</p>}
      {shown ? (
        <View inv={shown} />
      ) : (
        !history.loading && <p className="muted">No investigations yet.</p>
      )}
      {earlier.length > 0 && (
        <>
          <h3>Earlier investigations</h3>
          <ul>
            {earlier.map((i) => (
              <li key={i.id}>
                <button type="button" className="secondary" onClick={() => setCurrent(i)}>
                  {fmtTime(i.created_at)}
                </button>{" "}
                {i.status}
                {i.outcome ? ` · ${i.outcome}` : ""} · {i.provider ?? "—"}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
