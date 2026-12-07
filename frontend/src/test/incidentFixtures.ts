import type {
  IncidentDetailResponse,
  IncidentEvidenceResponse,
  IncidentListResponse,
  IncidentSummaryItem,
} from "../types/api";

export function makeSyntheticIncidentSummary(
  overrides: Partial<IncidentSummaryItem> = {},
): IncidentSummaryItem {
  return {
    incident_id: "INC-20261207-0001",
    version: 1,
    title: "API gateway 5xx error spike",
    category: "NETWORK",
    severity: "HIGH",
    status: "DETECTED",
    components_affected: ["api-gateway", "auth-proxy"],
    sources: ["LOGS", "METRICS"],
    created_at: "2026-12-07T08:00:00.000000Z",
    updated_at: "2026-12-07T08:15:00.000000Z",
    acknowledged_by: null,
    acknowledged_at: null,
    resolved_by: null,
    resolved_at: null,
    closed_by: null,
    closed_at: null,
    ...overrides,
  };
}

export function makeSyntheticIncidentList(
  overrides: Partial<IncidentListResponse> = {},
): IncidentListResponse {
  const items = overrides.items ?? [
    makeSyntheticIncidentSummary(),
    makeSyntheticIncidentSummary({
      incident_id: "INC-20261207-0002",
      version: 2,
      title: "Redis connection pool saturation",
      category: "CONTAINER",
      severity: "CRITICAL",
      status: "INVESTIGATING",
      components_affected: ["redis-primary"],
      sources: ["DOCKER", "METRICS"],
      acknowledged_by: "op_user",
      acknowledged_at: "2026-12-07T08:10:00.000000Z",
    }),
  ];

  return {
    items,
    total: overrides.total ?? items.length,
    limit: overrides.limit ?? 20,
    offset: overrides.offset ?? 0,
  };
}

export function makeSyntheticIncidentDetail(
  overrides: Partial<IncidentDetailResponse> = {},
): IncidentDetailResponse {
  const base = makeSyntheticIncidentSummary(overrides);
  return {
    ...base,
    description: "Elevated 502 responses from upstream worker pool after connection burst.",
    detected_at: base.created_at,
    resolution_notes: null,
    correlation: {
      alert_count: 6,
      unique_fingerprints: 2,
      cascading_failure: true,
      cascade_chain: ["auth-proxy", "api-gateway"],
      root_cause_precedence: "tier_1_deterministic",
    },
    root_cause: {
      title: "Upstream worker connection pool exhausted",
      description: "Connection pool saturation caused keepalive resets across 3 replicas.",
      confidence: 0.89,
      tier: "tier_1_deterministic",
      evidence_refs: ["EVID-LOG-01", "EVID-METRIC-02"],
      supporting_evidence: ["502 Bad Gateway burst on /api/v1/health"],
      inferred_explanations: ["Upstream keepalive timeout mismatch"],
      contradicting_evidence: [],
      is_confirmed: true,
      is_unsupported: false,
    },
    alternative_hypotheses: [
      {
        title: "Transient DNS lookup jitter",
        description: "Minor CoreDNS latency bump observed concurrently.",
        confidence: 0.34,
        tier: "tier_2_ai",
        evidence_refs: ["EVID-LOG-01"],
        supporting_evidence: ["Two DNS timeout warnings recorded"],
        inferred_explanations: ["Could amplify initial retry storm"],
        contradicting_evidence: ["DNS error rate stayed below 0.2%"],
        is_confirmed: false,
        is_unsupported: false,
      },
    ],
    recommendations: [
      {
        action_id: "ACT-DIAG-01",
        title: "Inspect gateway upstream pool stats",
        description: "Verify active connections and queue depth before scaling.",
        action_type: "diagnostic",
        risk_level: "SAFE",
        command: "kubectl logs deploy/api-gateway --tail=100",
        verification_step: "Confirm 5xx rate drops below 0.5%.",
        advisory_warning: "Advisory only — inspect cluster state before executing manually.",
      },
    ],
    evidence_refs: ["EVID-LOG-01", "EVID-METRIC-02"],
    related_incidents: ["INC-20261206-0099"],
    timeline: [
      {
        timestamp: "2026-12-07T08:00:00.000000Z",
        source: "LOGS",
        component: "api-gateway",
        event: "Sustained HTTP 502 error spike detected",
        severity: "HIGH",
      },
    ],
    status_history: [],
    ...overrides,
  };
}

export function makeSyntheticIncidentEvidence(
  overrides: Partial<IncidentEvidenceResponse> = {},
): IncidentEvidenceResponse {
  return {
    incident_id: "INC-20261207-0001",
    has_evidence: true,
    total: 2,
    limit: 20,
    offset: 0,
    catalog_entries: [
      {
        evidence_id: "EVID-LOG-01",
        summary: "Upstream connection refused on port 8080 ([REDACTED_SECRET])",
      },
      {
        evidence_id: "EVID-METRIC-02",
        summary: "http_5xx_rate spiked to 18.4 req/s",
      },
    ],
    log_snippets: ["ERROR upstream pool exhausted connecting to backend:8080"],
    metric_anomalies: {
      http_5xx_rate: 18.4,
      p99_latency_ms: 940.5,
    },
    container_states: [
      {
        name: "api-gateway",
        restarts: 2,
        ready: true,
      },
    ],
    k8s_events: [
      {
        reason: "Unhealthy",
        message: "Readiness probe failed briefly",
      },
    ],
    probe_failures: [
      {
        probe: "readiness",
        status_code: 503,
      },
    ],
    ...overrides,
  };
}
