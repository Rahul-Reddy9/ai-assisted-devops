import type { HealthDetailsResponse, JobListResponse, JobResponse } from "../types/api";

export function makeSyntheticHealthDetails(
  overrides: Partial<HealthDetailsResponse> = {},
): HealthDetailsResponse {
  return {
    liveness: {
      status: "healthy",
      service: "devops-ai",
      version: "0.1.0",
      uptime_seconds: 3725,
      timestamp: "2026-12-04T06:00:00+00:00",
    },
    readiness_status_code: 200,
    readiness: {
      status: "ready",
      service: "devops-ai",
      version: "0.1.0",
      checks: {
        sqlite: { status: "healthy", message: "Synthetic schema OK" },
      },
      timestamp: "2026-12-04T06:00:00+00:00",
    },
    capabilities: {
      gemini_configured: true,
      github_configured: false,
      prometheus_configured: true,
    },
    ...overrides,
  };
}

export function makeSyntheticJob(overrides: Partial<JobResponse> = {}): JobResponse {
  return {
    id: "job-synthetic-001",
    job_type: "synthetic_diagnostics",
    status: "queued",
    cancel_requested: false,
    timeout_seconds: 60,
    queue_deadline_at: "2026-12-04T06:05:00+00:00",
    deadline_at: null,
    created_by: "u-operator",
    payload: { target: "synthetic-cluster-01" },
    result: null,
    error_message: null,
    progress: 0,
    created_at: "2026-12-04T06:00:00+00:00",
    started_at: null,
    finished_at: null,
    ...overrides,
  };
}

export function makeSyntheticJobList(
  overrides: Partial<JobListResponse> = {},
): JobListResponse {
  const defaultItems: JobResponse[] = [
    makeSyntheticJob({
      id: "job-synthetic-001",
      job_type: "synthetic_scan",
      status: "running",
      progress: 45,
      started_at: "2026-12-04T06:00:10+00:00",
    }),
    makeSyntheticJob({
      id: "job-synthetic-002",
      job_type: "synthetic_report",
      status: "succeeded",
      progress: 100,
      result: { summary: "Synthetic report complete" },
      started_at: "2026-12-04T05:50:00+00:00",
      finished_at: "2026-12-04T05:50:12+00:00",
    }),
  ];

  const items = overrides.items ?? defaultItems;
  return {
    items,
    total: overrides.total ?? items.length,
    limit: overrides.limit ?? 10,
    offset: overrides.offset ?? 0,
  };
}
