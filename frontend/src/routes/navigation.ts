import type { NavRouteItem } from "../types/navigation";

export const NAV_ROUTES: NavRouteItem[] = [
  {
    path: "/overview",
    label: "Overview",
    shortDescription: "Infrastructure status, readiness posture, and active control plane summary.",
    icon: "overview",
    stageLabel: "Stage 9.4.3",
    plannedEndpoints: [
      "GET /api/v1/health/components",
      "GET /api/v1/health/details",
      "GET /api/v1/metrics/summary",
      "GET /api/v1/jobs",
    ],
  },
  {
    path: "/observability",
    label: "Observability",
    shortDescription: "Component probe diagnostics, HTTP latency summaries, and Prometheus series.",
    icon: "observability",
    stageLabel: "Stage 9.4.2.2",
    plannedEndpoints: [
      "GET /api/v1/health/components",
      "GET /api/v1/metrics/summary",
      "GET /api/v1/metrics/timeseries",
    ],
  },
  {
    path: "/incidents",
    label: "Incidents",
    shortDescription:
      "Operational incident triage, root-cause inspection, evidence review, and lifecycle management.",
    icon: "incidents",
    stageLabel: "Stage 9.5.3",
    plannedEndpoints: [
      "GET /api/v1/incidents",
      "GET /api/v1/incidents/{id}",
      "GET /api/v1/incidents/{id}/evidence",
      "POST /api/v1/incidents/{id}/acknowledge",
      "PATCH /api/v1/incidents/{id}",
      "POST /api/v1/incidents/{id}/resolve",
    ],
  },
  {
    path: "/knowledge",
    label: "Knowledge",
    shortDescription:
      "Knowledge base ingestion, semantic search, grounded Q&A, and verified source citations.",
    icon: "knowledge",
    stageLabel: "Phase 13.4",
    plannedEndpoints: [
      "GET /api/v1/knowledge/documents",
      "POST /api/v1/knowledge/documents/upload",
      "POST /api/v1/knowledge/documents/text",
      "POST /api/v1/knowledge/search",
      "POST /api/v1/knowledge/query",
      "DELETE /api/v1/knowledge/documents/{id}",
    ],
  },
  {
    path: "/finops",
    label: "FinOps",
    shortDescription: "Cloud spend anomaly detection, idle resource advisories, and usage forecasts.",
    icon: "finops",
    stageLabel: "Stage 9.4.4",
    plannedEndpoints: ["Planned: /api/v1/finops/* (not implemented on backend yet)"],
  },
  {
    path: "/ci-cd",
    label: "CI/CD",
    shortDescription: "Repository workflow runs, container verification status, and release visibility.",
    icon: "cicd",
    stageLabel: "Stage 9.4.5",
    plannedEndpoints: ["Planned: /api/v1/deployments/* (not implemented on backend yet)"],
  },
  {
    path: "/integrations",
    label: "Integrations",
    shortDescription: "Configured service posture for Ollama, Gemini, Prometheus, Grafana, and GitHub.",
    icon: "integrations",
    stageLabel: "Stage 9.4.2.2 / 9.4.6",
    plannedEndpoints: ["GET /api/v1/health/details", "GET /api/v1/health/components"],
  },
  {
    path: "/settings",
    label: "Settings",
    shortDescription: "Authenticated session context, RBAC permissions, and administration controls.",
    icon: "settings",
    stageLabel: "Stage 9.4.6",
    plannedEndpoints: [
      "GET /api/v1/auth/me (active)",
      "GET /api/v1/auth/users (admin)",
      "GET /api/v1/auth/audit (admin)",
    ],
  },
];

export function findNavRoute(pathname: string): NavRouteItem | undefined {
  return NAV_ROUTES.find(
    (item) => pathname === item.path || pathname.startsWith(`${item.path}/`),
  );
}
