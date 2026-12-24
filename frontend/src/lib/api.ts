/**
 * API client for the DataOps AI backend (frozen contract: docs/PHASE1_CONTRACT.md §4).
 *
 * - The access token lives in a module-level variable only. It is never written to
 *   localStorage / sessionStorage / document.cookie. A page reload loses it; the app
 *   restores the session via POST /auth/refresh (httpOnly cookie).
 * - Every request uses credentials: "include". Refresh/logout send X-DataOps-CSRF: 1.
 * - A 401 on an authenticated call triggers ONE single-flight refresh and ONE retry.
 */

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000"
).replace(/\/+$/, "");

const API_PREFIX = "/api/v1";

/** Per-request timeout. A cold free-tier service answers nothing for up to ~1 minute. */
export const REQUEST_TIMEOUT_MS = 8000;

export type Role = "viewer" | "operator" | "admin";

export interface TokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
}

export interface Operator {
  id: string;
  email: string;
  role: Role;
  recovery_execute_scope: boolean;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: unknown;
  readonly requestId: string | null;
  /** Seconds, from the Retry-After header (429), if present and numeric. */
  readonly retryAfterSeconds: number | null;

  constructor(init: {
    status: number;
    code: string;
    message: string;
    details?: unknown;
    requestId?: string | null;
    retryAfterSeconds?: number | null;
  }) {
    super(init.message);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.details = init.details ?? null;
    this.requestId = init.requestId ?? null;
    this.retryAfterSeconds = init.retryAfterSeconds ?? null;
  }
}

// ---- in-memory token -------------------------------------------------------

let accessToken: string | null = null;

export function getAccessToken(): string | null {
  return accessToken;
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

// ---- unauthenticated notification -----------------------------------------

type UnauthenticatedHandler = () => void;
let onUnauthenticated: UnauthenticatedHandler | null = null;

/** The auth provider registers here to redirect to /login when refresh fails. */
export function setUnauthenticatedHandler(h: UnauthenticatedHandler | null): void {
  onUnauthenticated = h;
}

// ---- low level -------------------------------------------------------------

async function parseError(res: Response): Promise<ApiError> {
  let code = "UNKNOWN_ERROR";
  let message = `Request failed (${res.status})`;
  let details: unknown = null;
  let requestId: string | null = res.headers.get("X-Request-ID");
  try {
    const body: unknown = await res.json();
    const env = (body as { error?: Record<string, unknown> } | null)?.error;
    if (env && typeof env === "object") {
      if (typeof env.code === "string") code = env.code;
      if (typeof env.message === "string") message = env.message;
      details = env.details ?? null;
      if (typeof env.request_id === "string") requestId = env.request_id;
    }
  } catch {
    // Non-JSON body (e.g. proxy error page): keep the defaults.
  }
  const ra = Number(res.headers.get("Retry-After"));
  return new ApiError({
    status: res.status,
    code,
    message,
    details,
    requestId,
    retryAfterSeconds: Number.isFinite(ra) && ra > 0 ? ra : null,
  });
}

interface RawOptions {
  method?: string;
  body?: unknown;
  bearer?: boolean;
  csrf?: boolean;
}

async function rawRequest(path: string, opts: RawOptions = {}): Promise<Response> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (opts.csrf) headers["X-DataOps-CSRF"] = "1";
  if (opts.bearer && accessToken) headers["Authorization"] = `Bearer ${accessToken}`;

  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), REQUEST_TIMEOUT_MS);
  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}${API_PREFIX}${path}`, {
      method: opts.method ?? "GET",
      headers,
      credentials: "include",
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: ctl.signal,
    });
  } catch {
    throw new ApiError({
      status: 0,
      code: ctl.signal.aborted ? "TIMEOUT" : "NETWORK_ERROR",
      message: ctl.signal.aborted ? "The server took too long to respond." : "Could not reach the server.",
    });
  } finally {
    clearTimeout(timer);
  }
  if (!res.ok) throw await parseError(res);
  return res;
}

/**
 * True when the failure means "the service may be asleep / unreachable" (network error,
 * timeout, 502/503/504). This is NEVER a reason to log the user out; only 401 is.
 */
export function isUnavailableError(e: unknown): boolean {
  return (
    e instanceof ApiError &&
    (e.status === 0 || e.status === 502 || e.status === 503 || e.status === 504)
  );
}

/** GET {API}/healthz (unauthenticated, no credentials). Resolves false on any failure. */
export async function pingHealth(): Promise<boolean> {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), REQUEST_TIMEOUT_MS);
  try {
    const res = await fetch(`${API_BASE_URL}/healthz`, {
      method: "GET",
      headers: { Accept: "application/json" },
      signal: ctl.signal,
    });
    return res.ok;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

// ---- refresh (single-flight) ----------------------------------------------

let refreshInFlight: Promise<TokenResponse> | null = null;

/**
 * Exchange the refresh cookie for a new access token. Concurrent callers share one
 * request: the backend rotates the refresh token on every call, so a second parallel
 * call would present an already-rotated token and trip reuse detection.
 */
export function refreshSession(): Promise<TokenResponse> {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      try {
        const res = await rawRequest("/auth/refresh", { method: "POST", csrf: true });
        const tok = (await res.json()) as TokenResponse;
        setAccessToken(tok.access_token);
        return tok;
      } catch (e) {
        // An unreachable service says nothing about the session: keep state as is.
        if (!isUnavailableError(e)) setAccessToken(null);
        throw e;
      }
    })().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

// ---- authenticated request -------------------------------------------------

export async function apiRequest<T>(
  path: string,
  opts: { method?: string; body?: unknown; csrf?: boolean } = {},
): Promise<T> {
  const send = () => rawRequest(path, { ...opts, bearer: true });
  let res: Response;
  try {
    res = await send();
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 401) throw e;
    try {
      await refreshSession();
    } catch (re) {
      // Service asleep during the refresh: surface that, do not log out.
      if (isUnavailableError(re)) throw re;
      onUnauthenticated?.();
      throw e;
    }
    try {
      res = await send(); // exactly one retry
    } catch (e2) {
      if (e2 instanceof ApiError && e2.status === 401) {
        setAccessToken(null);
        onUnauthenticated?.();
      }
      throw e2;
    }
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

// ---- endpoints -------------------------------------------------------------

export async function login(email: string, password: string): Promise<TokenResponse> {
  const res = await rawRequest("/auth/login", {
    method: "POST",
    body: { email, password },
  });
  const tok = (await res.json()) as TokenResponse;
  setAccessToken(tok.access_token);
  return tok;
}

export async function logout(): Promise<void> {
  try {
    await apiRequest<void>("/auth/logout", { method: "POST", csrf: true });
  } finally {
    // Whatever the server said, this browser session is over.
    setAccessToken(null);
  }
}

export function fetchMe(): Promise<Operator> {
  return apiRequest<Operator>("/auth/me");
}

// ---- read-only observability endpoints (docs/PHASE2_CONTRACT.md section 7) --

export type ObservedHealth = "healthy" | "failed" | "unknown";

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export interface OverviewItem {
  pipeline_id: string;
  slug: string;
  display_name: string;
  latest_run_status: string | null;
  observed_health: ObservedHealth;
  is_breached: boolean | null;
  last_synced_at: string | null;
  open_incident_count?: number;
}

export interface PipelineInfo {
  id: string;
  slug: string;
  display_name: string;
  declared_schedule: string;
  declared_schedule_interval_seconds: number;
  job_timeout_seconds: number;
  has_run_id_correlator: boolean;
  freshness_threshold_seconds: number;
  partial_streak_threshold?: number;
  connector_unavailable_threshold?: number;
  is_simulated: boolean;
}

export interface ConnectorHealth {
  status: "ok" | "error";
  consecutive_poll_failures: number;
  last_successful_poll_at: string | null;
  last_poll_error: string | null;
}

export interface Freshness {
  pipeline_id: string;
  slug: string;
  observed_health: ObservedHealth;
  is_breached: boolean | null;
  connector_health: ConnectorHealth;
  last_known_run_at: string | null;
  freshness_threshold_seconds: number;
}

export interface RunSummary {
  id: string;
  pipeline_id: string;
  external_run_key: string;
  started_at: string | null;
  ended_at: string | null;
  duration_ms: number | null;
  raw_status: string;
  normalized_status: string;
  rows_processed: number | null;
  rows_failed: number | null;
  error_summary: string | null;
}

export interface RunDetail extends RunSummary {
  raw_error_detail: unknown;
  source_payload: unknown;
}

export interface RunSourceResult {
  source: string;
  status: string;
  api_calls: number | null;
  rows_written: number | null;
  error_message: string | null;
}

function query(params: Record<string, string | number | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

const seg = encodeURIComponent;

export const fetchOverview = () =>
  apiRequest<{ items: OverviewItem[] }>("/metrics/overview");

export const fetchPipeline = (idOrSlug: string) =>
  apiRequest<PipelineInfo>(`/pipelines/${seg(idOrSlug)}`);

export const fetchFreshness = (idOrSlug: string) =>
  apiRequest<Freshness>(`/pipelines/${seg(idOrSlug)}/freshness`);

export const fetchRuns = (
  idOrSlug: string,
  opts: { cursor?: string | null; limit?: number; status?: string } = {},
) =>
  apiRequest<Page<RunSummary>>(
    `/pipelines/${seg(idOrSlug)}/runs${query({ cursor: opts.cursor, limit: opts.limit, status: opts.status })}`,
  );

export const fetchRunSources = (idOrSlug: string, runId: string) =>
  apiRequest<Page<RunSourceResult>>(
    `/pipelines/${seg(idOrSlug)}/runs/${seg(runId)}/sources`,
  );

// ---- incidents (docs/PHASE3_CONTRACT.md section 6) -------------------------

export interface Incident {
  id: string;
  pipeline_id: string;
  pipeline_slug: string | null;
  type: string;
  severity: "info" | "warning" | "critical";
  status: "open" | "acknowledged" | "resolved";
  lifecycle_state: string;
  triggering_pipeline_run_id: string | null;
  summary: string;
  evidence: Record<string, unknown> | null;
  detected_at: string;
  resolved_at: string | null;
  acknowledged_by_id: string | null;
  acknowledged_at: string | null;
  condition_cleared_at: string | null;
  allowed_actions: string[];
  is_simulated?: boolean;
}

export interface IncidentEvent {
  id: string;
  actor: string;
  event_type: string;
  from_state: string | null;
  to_state: string | null;
  detail: Record<string, unknown> | null;
  occurred_at: string;
}

export type ResolutionMethod =
  | "system_detected_recovery"
  | "manual_override"
  | "automated_revalidation";

export const fetchIncidents = (
  opts: { cursor?: string | null; limit?: number; openOnly?: boolean; pipelineId?: string } = {},
) =>
  apiRequest<Page<Incident>>(
    `/incidents${query({
      cursor: opts.cursor,
      limit: opts.limit,
      open_only: opts.openOnly ? "true" : undefined,
      pipeline_id: opts.pipelineId,
    })}`,
  );

export const fetchIncident = (id: string) => apiRequest<Incident>(`/incidents/${seg(id)}`);

export const fetchTimeline = (id: string, opts: { cursor?: string | null } = {}) =>
  apiRequest<Page<IncidentEvent>>(
    `/incidents/${seg(id)}/timeline${query({ cursor: opts.cursor, limit: 100 })}`,
  );

const post = <T>(id: string, action: string, body?: unknown) =>
  apiRequest<T>(`/incidents/${seg(id)}/${action}`, { method: "POST", body: body ?? {} });

export const acknowledgeIncident = (id: string) => post<Incident>(id, "acknowledge");
export const unacknowledgeIncident = (id: string) => post<Incident>(id, "unacknowledge");
export const commentIncident = (id: string, text: string) =>
  post<Incident>(id, "comments", { text });
export const resolveIncident = (id: string, method: ResolutionMethod, reason?: string) =>
  post<Incident>(id, "resolve", {
    resolution_method: method,
    ...(reason ? { resolution_reason: reason } : {}),
  });
export const closeIncident = (id: string, reason?: string) =>
  post<Incident>(id, "close-no-action", reason ? { reason } : {});
export const reopenIncident = (id: string, reason?: string) =>
  post<Incident>(id, "reopen", reason ? { reason } : {});

// ---- investigations (docs/PHASE4_CONTRACT.md sections 9-10) -----------------
// All AI-derived strings are untrusted: they must only ever be rendered as text.

export interface IntelligenceStatus {
  enabled: boolean;
  provider: string;
  live_enabled: boolean;
  live_ready: boolean;
  reasons: string[];
  models: { investigation: string; alt: string | null; embedding: string };
  prices_as_of: string | null;
  budgets: { daily: number | null; monthly: number | null; eval: number | null };
  spent: { day: number | null; month: number | null };
  remaining: { day: number | null; month: number | null };
  uncertain_usd: number | null;
  workers: number;
}

export interface Hypothesis {
  statement: string;
  confidence_level: "low" | "medium" | "high";
  confidence_basis?: string;
  supporting_evidence_ids: string[];
}

export interface ClaimRef {
  claim: string;
  evidence_ids: string[];
}

export interface DiagnosticAction {
  action_type: string;
  description: string;
  rationale?: string;
  evidence_ids: string[];
}

export interface InvestigationResult {
  incident_summary?: string;
  scope?: string;
  root_cause_hypotheses?: Hypothesis[];
  supporting_evidence?: ClaimRef[];
  contradicting_evidence?: ClaimRef[];
  missing_information?: string[];
  recommended_diagnostic_actions?: DiagnosticAction[];
  outcome?: string;
}

export interface EvidenceBlock {
  id: string;
  type?: string;
  source_ref?: { table?: string; id?: string } | null;
  origin?: string;
  text?: string;
}

export interface Investigation {
  id: string;
  incident_id: string;
  status: "pending" | "running" | "completed" | "failed";
  outcome: "hypotheses" | "insufficient_evidence" | "degraded" | null;
  provider: string | null;
  model: string | null;
  prompt_version: string | null;
  schema_version: string | null;
  confidence_level: "low" | "medium" | "high" | null;
  confidence_note: string;
  result: InvestigationResult | null;
  evidence: EvidenceBlock[];
  retrieved: Record<string, unknown>[];
  citation_validation: Record<string, unknown> | null;
  error_code: string | null;
  error_detail: string | null;
  usage: {
    input_tokens: number | null;
    cached_input_tokens: number | null;
    output_tokens: number | null;
    reasoning_tokens: number | null;
    cost_usd: number | null;
    cost_basis: string;
  } | null;
  latency_ms: number | null;
  is_simulated: boolean;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface InvestigationCreated {
  investigation: Investigation;
  created: boolean;
  cached: boolean;
}

export const fetchIntelligenceStatus = () =>
  apiRequest<IntelligenceStatus>("/intelligence/status");

export const fetchInvestigations = (incidentId: string) =>
  apiRequest<Page<Investigation>>(`/incidents/${seg(incidentId)}/investigations?limit=10`);

export const fetchInvestigation = (id: string) =>
  apiRequest<Investigation>(`/investigations/${seg(id)}`);

export const startInvestigation = (incidentId: string, model?: "default" | "alt") =>
  apiRequest<InvestigationCreated>(`/incidents/${seg(incidentId)}/investigations`, {
    method: "POST",
    body: model ? { model } : {},
  });

// ---- recovery and simulation (ADR 0013) --------------------------------------

export interface Recommendation {
  action_type: string;
  rationale: string;
  deep_link: string | null;
  copyable_command: string | null;
}

export interface Recommendations {
  incident_id: string;
  can_propose: boolean;
  affected_source_keys: string[];
  items: Recommendation[];
}

export interface RecoveryAction {
  id: string;
  incident_id: string;
  pipeline_slug: string | null;
  is_simulated: boolean;
  action_type: string;
  executor: string;
  status: string;
  affected_source_keys: string[];
  rationale: string;
  deep_link: string | null;
  copyable_command: string | null;
  proposed_at: string;
  validation_result: string | null;
}

export interface AuditEvent {
  id: string;
  from_status: string | null;
  to_status: string;
  actor: string;
  occurred_at: string;
  detail: Record<string, unknown>;
}

export const fetchRecommendations = (incidentId: string) =>
  apiRequest<Recommendations>(`/incidents/${seg(incidentId)}/recovery-recommendations`);
export const fetchRecoveryActions = (incidentId: string) =>
  apiRequest<RecoveryAction[]>(`/incidents/${seg(incidentId)}/recovery-actions`);
export const fetchAllRecoveryActions = () => apiRequest<RecoveryAction[]>("/recovery-actions");
export const fetchAudit = (actionId: string) =>
  apiRequest<AuditEvent[]>(`/recovery-actions/${seg(actionId)}/audit`);
export const proposeRecovery = (
  incidentId: string,
  body: { action_type: string; simulated_outcome?: "recover" | "fail" },
) =>
  apiRequest<RecoveryAction>(`/incidents/${seg(incidentId)}/recovery-actions`, {
    method: "POST",
    body,
  });
export const recoveryStep = (
  actionId: string,
  step: "approve" | "reject" | "execute" | "validate",
  body: Record<string, string> = {},
) =>
  apiRequest<RecoveryAction>(`/recovery-actions/${seg(actionId)}/${step}`, {
    method: "POST",
    body,
  });

export interface ScenarioCatalogue {
  scenarios: { key: string; title: string; description: string; incident_type: string }[];
  pipeline_templates: { key: string; display_name: string }[];
}

export interface SimulationRun {
  id: string;
  scenario_key: string;
  pipeline_slug: string;
  status: string;
  started_at: string;
  resulting_incident_id: string | null;
}

export const fetchScenarios = () => apiRequest<ScenarioCatalogue>("/simulation/scenarios");
export const fetchSimulationRuns = () => apiRequest<SimulationRun[]>("/simulation/runs");
export const startSimulation = (scenario_key: string, pipeline_template: string) =>
  apiRequest<SimulationRun>("/simulation/runs", {
    method: "POST",
    body: { scenario_key, pipeline_template },
  });
export const cleanupSimulation = (id: string) =>
  apiRequest<SimulationRun>(`/simulation/runs/${seg(id)}`, { method: "DELETE" });
