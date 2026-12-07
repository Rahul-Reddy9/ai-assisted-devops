import type {
  AcknowledgeIncidentRequest,
  IncidentCategory,
  IncidentCorrelationSummary,
  IncidentDetailResponse,
  IncidentEvidenceCatalogItem,
  IncidentEvidenceResponse,
  IncidentListResponse,
  IncidentRecommendation,
  IncidentRootCauseHypothesis,
  IncidentSeverity,
  IncidentSortField,
  IncidentSource,
  IncidentStatus,
  IncidentStatusHistoryEntry,
  IncidentSummaryItem,
  IncidentTimelineEntry,
  RecommendationRiskLevel,
  ResolveIncidentRequest,
  SortOrder,
  UpdateIncidentStatusRequest,
} from "../types/api";
import { ApiClientError } from "../utils/errors";
import { apiRequest } from "./apiClient";

export const INCIDENT_STATUSES: readonly IncidentStatus[] = [
  "DETECTED",
  "CORRELATED",
  "INVESTIGATING",
  "ANALYZED",
  "RESOLVED",
  "CLOSED",
] as const;

export const INCIDENT_SEVERITIES: readonly IncidentSeverity[] = [
  "CRITICAL",
  "HIGH",
  "MEDIUM",
  "LOW",
  "INFO",
] as const;

export const INCIDENT_CATEGORIES: readonly IncidentCategory[] = [
  "INFRASTRUCTURE",
  "CONTAINER",
  "APPLICATION",
  "NETWORK",
  "PROVIDER",
  "UNKNOWN",
] as const;

export const INCIDENT_SOURCES: readonly IncidentSource[] = [
  "LOGS",
  "METRICS",
  "HEALTH_PROBE",
  "DOCKER",
  "KUBERNETES",
  "MANUAL",
] as const;

export const INCIDENT_SORT_FIELDS: readonly IncidentSortField[] = [
  "updated_at",
  "created_at",
  "severity",
  "status",
] as const;

export const SORT_ORDERS: readonly SortOrder[] = ["desc", "asc"] as const;

export const ALLOWED_INCIDENT_TRANSITIONS: Record<IncidentStatus, readonly IncidentStatus[]> = {
  DETECTED: ["CORRELATED", "INVESTIGATING", "ANALYZED", "RESOLVED", "CLOSED"],
  CORRELATED: ["INVESTIGATING", "ANALYZED", "RESOLVED", "CLOSED"],
  INVESTIGATING: ["ANALYZED", "RESOLVED", "CLOSED"],
  ANALYZED: ["INVESTIGATING", "RESOLVED", "CLOSED"],
  RESOLVED: ["INVESTIGATING", "CLOSED"],
  CLOSED: [],
};

export const DEFAULT_INCIDENTS_LIMIT = 20;
export const MAX_INCIDENTS_LIMIT = 100;
export const DEFAULT_EVIDENCE_LIMIT = 20;
export const MAX_EVIDENCE_LIMIT = 100;
export const MAX_PAGINATION_OFFSET = 100_000;
export const MAX_QUERY_STRING_LENGTH = 128;
export const MAX_NOTE_LENGTH = 1000;
export const MAX_RESOLUTION_SUMMARY_LENGTH = 2000;

const INCIDENT_ID_REGEX = /^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$/;

const STATUS_SET = new Set<string>(INCIDENT_STATUSES);
const SEVERITY_SET = new Set<string>(INCIDENT_SEVERITIES);
const CATEGORY_SET = new Set<string>(INCIDENT_CATEGORIES);
const SOURCE_SET = new Set<string>(INCIDENT_SOURCES);
const SORT_FIELD_SET = new Set<string>(INCIDENT_SORT_FIELDS);
const SORT_ORDER_SET = new Set<string>(SORT_ORDERS);
const RISK_LEVEL_SET = new Set<string>(["SAFE", "MODERATE", "DANGEROUS"]);

export function isValidIncidentStatus(value: string): value is IncidentStatus {
  return STATUS_SET.has(value);
}

export function isValidIncidentSeverity(value: string): value is IncidentSeverity {
  return SEVERITY_SET.has(value);
}

export function isValidIncidentCategory(value: string): value is IncidentCategory {
  return CATEGORY_SET.has(value);
}

export function isValidIncidentSource(value: string): value is IncidentSource {
  return SOURCE_SET.has(value);
}

export function isValidIncidentSortField(value: string): value is IncidentSortField {
  return SORT_FIELD_SET.has(value);
}

export function isValidSortOrder(value: string): value is SortOrder {
  return SORT_ORDER_SET.has(value);
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || value === undefined || typeof value === "string";
}

function isFiniteNonNegInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((entry) => typeof entry === "string");
}

function validationError(message: string): ApiClientError {
  return new ApiClientError({
    status: 422,
    code: "VALIDATION_ERROR",
    message,
  });
}

function malformedResponseError(message: string): ApiClientError {
  return new ApiClientError({
    status: 500,
    code: "INVALID_RESPONSE",
    message,
  });
}

export function isValidIncidentId(incidentId: string): boolean {
  const cleaned = typeof incidentId === "string" ? incidentId.trim() : "";
  return Boolean(cleaned) && !cleaned.includes("..") && INCIDENT_ID_REGEX.test(cleaned);
}

export function validateIncidentId(incidentId: string): string {
  const cleaned = typeof incidentId === "string" ? incidentId.trim() : "";
  if (!cleaned || cleaned.includes("..") || !INCIDENT_ID_REGEX.test(cleaned)) {
    throw validationError("Malformed incident identifier.");
  }
  return cleaned;
}

function validateSummaryItem(raw: unknown): IncidentSummaryItem {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed incident summary payload from API server.");
  }
  if (
    typeof raw.incident_id !== "string" ||
    raw.incident_id.trim().length === 0 ||
    typeof raw.version !== "number" ||
    !Number.isInteger(raw.version) ||
    raw.version < 1 ||
    typeof raw.title !== "string" ||
    typeof raw.category !== "string" ||
    !CATEGORY_SET.has(raw.category) ||
    typeof raw.severity !== "string" ||
    !SEVERITY_SET.has(raw.severity) ||
    typeof raw.status !== "string" ||
    !STATUS_SET.has(raw.status) ||
    !isStringArray(raw.components_affected) ||
    !Array.isArray(raw.sources) ||
    !raw.sources.every((s) => typeof s === "string" && SOURCE_SET.has(s)) ||
    typeof raw.created_at !== "string" ||
    typeof raw.updated_at !== "string" ||
    !isNullableString(raw.acknowledged_by) ||
    !isNullableString(raw.acknowledged_at) ||
    !isNullableString(raw.resolved_by) ||
    !isNullableString(raw.resolved_at) ||
    !isNullableString(raw.closed_by) ||
    !isNullableString(raw.closed_at)
  ) {
    throw malformedResponseError("Incident summary item is missing required fields.");
  }

  return {
    incident_id: raw.incident_id,
    version: raw.version,
    title: raw.title,
    category: raw.category as IncidentCategory,
    severity: raw.severity as IncidentSeverity,
    status: raw.status as IncidentStatus,
    components_affected: raw.components_affected,
    sources: raw.sources as IncidentSource[],
    created_at: raw.created_at,
    updated_at: raw.updated_at,
    acknowledged_by: raw.acknowledged_by ?? null,
    acknowledged_at: raw.acknowledged_at ?? null,
    resolved_by: raw.resolved_by ?? null,
    resolved_at: raw.resolved_at ?? null,
    closed_by: raw.closed_by ?? null,
    closed_at: raw.closed_at ?? null,
  };
}

function validateIncidentListResponse(raw: unknown): IncidentListResponse {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed incident list response from API server.");
  }
  if (
    !Array.isArray(raw.items) ||
    !isFiniteNonNegInt(raw.total) ||
    !isFiniteNonNegInt(raw.limit) ||
    !isFiniteNonNegInt(raw.offset)
  ) {
    throw malformedResponseError("Incident list response is missing pagination fields.");
  }

  return {
    items: raw.items.map((item) => validateSummaryItem(item)),
    total: raw.total,
    limit: raw.limit,
    offset: raw.offset,
  };
}

function validateHypothesis(raw: unknown): IncidentRootCauseHypothesis {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed root-cause hypothesis payload from API server.");
  }
  if (
    typeof raw.title !== "string" ||
    typeof raw.description !== "string" ||
    typeof raw.confidence !== "number" ||
    !Number.isFinite(raw.confidence) ||
    typeof raw.tier !== "string" ||
    !isStringArray(raw.evidence_refs) ||
    !isStringArray(raw.supporting_evidence) ||
    !isStringArray(raw.inferred_explanations) ||
    !isStringArray(raw.contradicting_evidence) ||
    typeof raw.is_confirmed !== "boolean" ||
    typeof raw.is_unsupported !== "boolean"
  ) {
    throw malformedResponseError("Root-cause hypothesis is missing required fields.");
  }

  return {
    title: raw.title,
    description: raw.description,
    confidence: raw.confidence,
    tier: raw.tier,
    evidence_refs: raw.evidence_refs,
    supporting_evidence: raw.supporting_evidence,
    inferred_explanations: raw.inferred_explanations,
    contradicting_evidence: raw.contradicting_evidence,
    is_confirmed: raw.is_confirmed,
    is_unsupported: raw.is_unsupported,
  };
}

function validateRecommendation(raw: unknown): IncidentRecommendation {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed recommendation payload from API server.");
  }
  if (
    typeof raw.action_id !== "string" ||
    typeof raw.title !== "string" ||
    typeof raw.description !== "string" ||
    typeof raw.action_type !== "string" ||
    typeof raw.risk_level !== "string" ||
    !RISK_LEVEL_SET.has(raw.risk_level) ||
    !isNullableString(raw.command) ||
    typeof raw.verification_step !== "string" ||
    typeof raw.advisory_warning !== "string"
  ) {
    throw malformedResponseError("Incident recommendation is missing required fields.");
  }

  return {
    action_id: raw.action_id,
    title: raw.title,
    description: raw.description,
    action_type: raw.action_type,
    risk_level: raw.risk_level as RecommendationRiskLevel,
    command: raw.command ?? null,
    verification_step: raw.verification_step,
    advisory_warning: raw.advisory_warning,
  };
}

function validateTimelineEntry(raw: unknown): IncidentTimelineEntry {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed timeline entry from API server.");
  }
  if (
    typeof raw.timestamp !== "string" ||
    typeof raw.source !== "string" ||
    !SOURCE_SET.has(raw.source) ||
    typeof raw.component !== "string" ||
    typeof raw.event !== "string" ||
    typeof raw.severity !== "string" ||
    !SEVERITY_SET.has(raw.severity)
  ) {
    throw malformedResponseError("Timeline entry is missing required fields.");
  }

  return {
    timestamp: raw.timestamp,
    source: raw.source as IncidentSource,
    component: raw.component,
    event: raw.event,
    severity: raw.severity as IncidentSeverity,
  };
}

function validateStatusHistoryEntry(raw: unknown): IncidentStatusHistoryEntry {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed status history entry from API server.");
  }
  const fromStatus = raw.from_status ?? null;
  if (
    typeof raw.id !== "number" ||
    !Number.isInteger(raw.id) ||
    (fromStatus !== null && (typeof fromStatus !== "string" || !STATUS_SET.has(fromStatus))) ||
    typeof raw.to_status !== "string" ||
    !STATUS_SET.has(raw.to_status) ||
    typeof raw.action !== "string" ||
    typeof raw.actor_username !== "string" ||
    !isNullableString(raw.note) ||
    typeof raw.changed_at !== "string"
  ) {
    throw malformedResponseError("Status history entry is missing required fields.");
  }

  return {
    id: raw.id,
    from_status: fromStatus as IncidentStatus | null,
    to_status: raw.to_status as IncidentStatus,
    action: raw.action,
    actor_username: raw.actor_username,
    note: raw.note ?? null,
    changed_at: raw.changed_at,
  };
}

function validateCorrelationSummary(raw: unknown): IncidentCorrelationSummary {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed incident correlation summary from API server.");
  }
  if (
    !isFiniteNonNegInt(raw.alert_count) ||
    !isFiniteNonNegInt(raw.unique_fingerprints) ||
    typeof raw.cascading_failure !== "boolean" ||
    !isStringArray(raw.cascade_chain)
  ) {
    throw malformedResponseError("Incident correlation summary is missing required fields.");
  }

  return {
    alert_count: raw.alert_count,
    unique_fingerprints: raw.unique_fingerprints,
    cascading_failure: raw.cascading_failure,
    cascade_chain: raw.cascade_chain,
    root_cause_precedence: raw.root_cause_precedence ?? null,
  };
}

function validateIncidentDetailResponse(raw: unknown): IncidentDetailResponse {
  const summary = validateSummaryItem(raw);
  const record = raw as Record<string, unknown>;
  if (
    typeof record.description !== "string" ||
    typeof record.detected_at !== "string" ||
    !isNullableString(record.resolution_notes) ||
    !isStringArray(record.evidence_refs) ||
    !isStringArray(record.related_incidents) ||
    !Array.isArray(record.alternative_hypotheses) ||
    !Array.isArray(record.recommendations) ||
    !Array.isArray(record.timeline) ||
    !Array.isArray(record.status_history)
  ) {
    throw malformedResponseError("Incident detail response is missing required fields.");
  }

  const rootCause =
    record.root_cause === null || record.root_cause === undefined
      ? null
      : validateHypothesis(record.root_cause);

  return {
    ...summary,
    description: record.description,
    detected_at: record.detected_at,
    resolution_notes: record.resolution_notes ?? null,
    correlation: validateCorrelationSummary(record.correlation),
    root_cause: rootCause,
    alternative_hypotheses: record.alternative_hypotheses.map((item) => validateHypothesis(item)),
    recommendations: record.recommendations.map((item) => validateRecommendation(item)),
    evidence_refs: record.evidence_refs,
    related_incidents: record.related_incidents,
    timeline: record.timeline.map((item) => validateTimelineEntry(item)),
    status_history: record.status_history.map((item) => validateStatusHistoryEntry(item)),
  };
}

function validateEvidenceResponse(raw: unknown): IncidentEvidenceResponse {
  if (!isPlainRecord(raw)) {
    throw malformedResponseError("Malformed incident evidence payload from API server.");
  }
  if (
    typeof raw.incident_id !== "string" ||
    typeof raw.has_evidence !== "boolean" ||
    !isFiniteNonNegInt(raw.total) ||
    !isFiniteNonNegInt(raw.limit) ||
    !isFiniteNonNegInt(raw.offset) ||
    !Array.isArray(raw.catalog_entries) ||
    !isStringArray(raw.log_snippets) ||
    !isPlainRecord(raw.metric_anomalies) ||
    !Array.isArray(raw.container_states) ||
    !Array.isArray(raw.k8s_events) ||
    !Array.isArray(raw.probe_failures)
  ) {
    throw malformedResponseError("Incident evidence response is missing required fields.");
  }

  const catalogEntries: IncidentEvidenceCatalogItem[] = raw.catalog_entries.map((entry) => {
    if (
      !isPlainRecord(entry) ||
      typeof entry.evidence_id !== "string" ||
      typeof entry.summary !== "string"
    ) {
      throw malformedResponseError("Incident evidence catalog entry is malformed.");
    }
    return { evidence_id: entry.evidence_id, summary: entry.summary };
  });

  const metricAnomalies: Record<string, number> = {};
  for (const [key, val] of Object.entries(raw.metric_anomalies)) {
    if (typeof val !== "number" || !Number.isFinite(val)) {
      throw malformedResponseError("Metric anomaly entry must contain finite numbers.");
    }
    metricAnomalies[key] = val;
  }

  const ensureRecordArray = (arr: unknown[], label: string): Record<string, unknown>[] =>
    arr.map((item) => {
      if (!isPlainRecord(item)) {
        throw malformedResponseError(`Evidence ${label} item must be an object.`);
      }
      return item;
    });

  return {
    incident_id: raw.incident_id,
    has_evidence: raw.has_evidence,
    total: raw.total,
    limit: raw.limit,
    offset: raw.offset,
    catalog_entries: catalogEntries,
    log_snippets: raw.log_snippets,
    metric_anomalies: metricAnomalies,
    container_states: ensureRecordArray(raw.container_states, "container_states"),
    k8s_events: ensureRecordArray(raw.k8s_events, "k8s_events"),
    probe_failures: ensureRecordArray(raw.probe_failures, "probe_failures"),
  };
}

export interface IncidentListQueryOptions {
  status?: IncidentStatus | "";
  severity?: IncidentSeverity | "";
  category?: IncidentCategory | "";
  activeOnly?: boolean;
  source?: IncidentSource | "";
  component?: string;
  since?: string;
  until?: string;
  q?: string;
  sortBy?: IncidentSortField;
  sortOrder?: SortOrder;
  limit?: number;
  offset?: number;
  signal?: AbortSignal;
}

export async function fetchIncidents(
  options?: IncidentListQueryOptions,
): Promise<IncidentListResponse> {
  const params = new URLSearchParams();

  if (options?.status) {
    if (!isValidIncidentStatus(options.status)) {
      throw validationError(`Unsupported incident status '${options.status}'.`);
    }
    params.set("status", options.status);
  }
  if (options?.severity) {
    if (!isValidIncidentSeverity(options.severity)) {
      throw validationError(`Unsupported incident severity '${options.severity}'.`);
    }
    params.set("severity", options.severity);
  }
  if (options?.category) {
    if (!isValidIncidentCategory(options.category)) {
      throw validationError(`Unsupported incident category '${options.category}'.`);
    }
    params.set("category", options.category);
  }
  if (options?.activeOnly) {
    params.set("active_only", "true");
  }
  if (options?.source) {
    if (!isValidIncidentSource(options.source)) {
      throw validationError(`Unsupported alert source '${options.source}'.`);
    }
    params.set("source", options.source);
  }

  const component = options?.component?.trim() ?? "";
  if (component.length > 0) {
    if (component.length > MAX_QUERY_STRING_LENGTH) {
      throw validationError(
        `Component filter cannot exceed ${MAX_QUERY_STRING_LENGTH} characters.`,
      );
    }
    params.set("component", component);
  }

  const sinceRaw = options?.since?.trim() ?? "";
  const untilRaw = options?.until?.trim() ?? "";
  if (sinceRaw) {
    const parsedSince = Date.parse(sinceRaw);
    if (Number.isNaN(parsedSince)) {
      throw validationError("Invalid 'since' timestamp.");
    }
    params.set("since", new Date(parsedSince).toISOString());
  }
  if (untilRaw) {
    const parsedUntil = Date.parse(untilRaw);
    if (Number.isNaN(parsedUntil)) {
      throw validationError("Invalid 'until' timestamp.");
    }
    params.set("until", new Date(parsedUntil).toISOString());
  }
  if (sinceRaw && untilRaw && Date.parse(sinceRaw) > Date.parse(untilRaw)) {
    throw validationError("'since' timestamp must not be later than 'until' timestamp.");
  }

  const query = options?.q?.trim() ?? "";
  if (query.length > 0) {
    if (query.length > MAX_QUERY_STRING_LENGTH) {
      throw validationError(`Search query cannot exceed ${MAX_QUERY_STRING_LENGTH} characters.`);
    }
    params.set("q", query);
  }

  const sortBy = options?.sortBy ?? "updated_at";
  if (!isValidIncidentSortField(sortBy)) {
    throw validationError(`Unsupported sort field '${sortBy}'.`);
  }
  params.set("sort_by", sortBy);

  const sortOrder = options?.sortOrder ?? "desc";
  if (!isValidSortOrder(sortOrder)) {
    throw validationError(`Unsupported sort order '${sortOrder}'.`);
  }
  params.set("sort_order", sortOrder);

  const limit = options?.limit ?? DEFAULT_INCIDENTS_LIMIT;
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_INCIDENTS_LIMIT) {
    throw validationError(`Limit must be an integer between 1 and ${MAX_INCIDENTS_LIMIT}.`);
  }
  params.set("limit", String(limit));

  const offset = options?.offset ?? 0;
  if (!Number.isInteger(offset) || offset < 0 || offset > MAX_PAGINATION_OFFSET) {
    throw validationError(
      `Offset must be an integer between 0 and ${MAX_PAGINATION_OFFSET}.`,
    );
  }
  params.set("offset", String(offset));

  const payload = await apiRequest<unknown>(`/incidents?${params.toString()}`, {
    method: "GET",
    signal: options?.signal,
  });
  return validateIncidentListResponse(payload);
}

export async function fetchIncidentDetail(
  incidentId: string,
  options?: { signal?: AbortSignal },
): Promise<IncidentDetailResponse> {
  const cleanId = validateIncidentId(incidentId);
  const payload = await apiRequest<unknown>(`/incidents/${encodeURIComponent(cleanId)}`, {
    method: "GET",
    signal: options?.signal,
  });
  return validateIncidentDetailResponse(payload);
}

export async function fetchIncidentEvidence(
  incidentId: string,
  options?: { limit?: number; offset?: number; signal?: AbortSignal },
): Promise<IncidentEvidenceResponse> {
  const cleanId = validateIncidentId(incidentId);
  const limit = options?.limit ?? DEFAULT_EVIDENCE_LIMIT;
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_EVIDENCE_LIMIT) {
    throw validationError(`Evidence limit must be between 1 and ${MAX_EVIDENCE_LIMIT}.`);
  }
  const offset = options?.offset ?? 0;
  if (!Number.isInteger(offset) || offset < 0 || offset > MAX_PAGINATION_OFFSET) {
    throw validationError(
      `Evidence offset must be between 0 and ${MAX_PAGINATION_OFFSET}.`,
    );
  }

  const params = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  const payload = await apiRequest<unknown>(
    `/incidents/${encodeURIComponent(cleanId)}/evidence?${params.toString()}`,
    {
      method: "GET",
      signal: options?.signal,
    },
  );
  return validateEvidenceResponse(payload);
}

function validateOptionalVersion(expectedVersion?: number | null): number | undefined {
  if (expectedVersion === undefined || expectedVersion === null) {
    return undefined;
  }
  if (!Number.isInteger(expectedVersion) || expectedVersion < 1) {
    throw validationError("Expected version must be a positive integer.");
  }
  return expectedVersion;
}

export async function acknowledgeIncident(
  incidentId: string,
  body?: AcknowledgeIncidentRequest,
  options?: { signal?: AbortSignal },
): Promise<IncidentDetailResponse> {
  const cleanId = validateIncidentId(incidentId);
  const requestBody: AcknowledgeIncidentRequest = {};

  if (body?.note !== undefined && body.note !== null) {
    const trimmed = body.note.trim();
    if (trimmed.length > MAX_NOTE_LENGTH) {
      throw validationError(`Note cannot exceed ${MAX_NOTE_LENGTH} characters.`);
    }
    if (trimmed.length > 0) {
      requestBody.note = trimmed;
    }
  }

  const expectedVersion = validateOptionalVersion(body?.expected_version);
  if (expectedVersion !== undefined) {
    requestBody.expected_version = expectedVersion;
  }

  const payload = await apiRequest<unknown>(
    `/incidents/${encodeURIComponent(cleanId)}/acknowledge`,
    {
      method: "POST",
      body: requestBody,
      signal: options?.signal,
    },
  );
  return validateIncidentDetailResponse(payload);
}

export async function updateIncidentStatus(
  incidentId: string,
  body: UpdateIncidentStatusRequest,
  options?: { signal?: AbortSignal },
): Promise<IncidentDetailResponse> {
  const cleanId = validateIncidentId(incidentId);
  if (!body || !isValidIncidentStatus(body.status)) {
    throw validationError("A valid target incident status is required.");
  }

  const requestBody: UpdateIncidentStatusRequest = {
    status: body.status,
  };

  if (body.note !== undefined && body.note !== null) {
    const trimmed = body.note.trim();
    if (trimmed.length > MAX_NOTE_LENGTH) {
      throw validationError(`Transition note cannot exceed ${MAX_NOTE_LENGTH} characters.`);
    }
    if (trimmed.length > 0) {
      requestBody.note = trimmed;
    }
  }

  const expectedVersion = validateOptionalVersion(body.expected_version);
  if (expectedVersion !== undefined) {
    requestBody.expected_version = expectedVersion;
  }

  const payload = await apiRequest<unknown>(`/incidents/${encodeURIComponent(cleanId)}`, {
    method: "PATCH",
    body: requestBody,
    signal: options?.signal,
  });
  return validateIncidentDetailResponse(payload);
}

export async function resolveIncident(
  incidentId: string,
  body?: ResolveIncidentRequest,
  options?: { signal?: AbortSignal },
): Promise<IncidentDetailResponse> {
  const cleanId = validateIncidentId(incidentId);
  const requestBody: ResolveIncidentRequest = {};

  if (body?.resolution_summary !== undefined && body.resolution_summary !== null) {
    const trimmed = body.resolution_summary.trim();
    if (trimmed.length > MAX_RESOLUTION_SUMMARY_LENGTH) {
      throw validationError(
        `Resolution summary cannot exceed ${MAX_RESOLUTION_SUMMARY_LENGTH} characters.`,
      );
    }
    if (trimmed.length > 0) {
      requestBody.resolution_summary = trimmed;
    }
  }

  const expectedVersion = validateOptionalVersion(body?.expected_version);
  if (expectedVersion !== undefined) {
    requestBody.expected_version = expectedVersion;
  }

  const payload = await apiRequest<unknown>(
    `/incidents/${encodeURIComponent(cleanId)}/resolve`,
    {
      method: "POST",
      body: requestBody,
      signal: options?.signal,
    },
  );
  return validateIncidentDetailResponse(payload);
}
