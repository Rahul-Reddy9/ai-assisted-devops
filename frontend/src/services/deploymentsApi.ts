import type {
  DeploymentsHealthResponse,
  DeploymentsOverviewResponse,
  DeploymentsReleasesResponse,
  DeploymentsWorkflowsResponse,
} from "../types/api";
import { apiRequest } from "./apiClient";

export const DEPLOYMENTS_MAX_WORKFLOW_LIMIT = 50;
export const DEPLOYMENTS_MAX_RELEASE_LIMIT = 50;

export interface DeploymentWorkflowsQueryParams {
  limit?: number;
  branch?: string;
  status?: string;
}

export async function getDeploymentsOverview(
  workflowLimit = 5,
  signal?: AbortSignal,
): Promise<DeploymentsOverviewResponse> {
  const bounded = Math.max(1, Math.min(25, Math.trunc(workflowLimit)));
  return apiRequest<DeploymentsOverviewResponse>(`/deployments?workflow_limit=${bounded}`, {
    signal,
  });
}

export async function getDeploymentWorkflows(
  params: DeploymentWorkflowsQueryParams = {},
  signal?: AbortSignal,
): Promise<DeploymentsWorkflowsResponse> {
  const query = new URLSearchParams();
  if (params.limit !== undefined) {
    const bounded = Math.max(1, Math.min(DEPLOYMENTS_MAX_WORKFLOW_LIMIT, Math.trunc(params.limit)));
    query.set("limit", String(bounded));
  }
  if (params.branch && params.branch.trim().length > 0) {
    query.set("branch", params.branch.trim());
  }
  if (params.status && params.status.trim().length > 0) {
    query.set("status", params.status.trim());
  }
  const qs = query.toString();
  return apiRequest<DeploymentsWorkflowsResponse>(
    qs ? `/deployments/workflows?${qs}` : "/deployments/workflows",
    { signal },
  );
}

export async function getDeploymentReleases(
  limit = 10,
  signal?: AbortSignal,
): Promise<DeploymentsReleasesResponse> {
  const bounded = Math.max(1, Math.min(DEPLOYMENTS_MAX_RELEASE_LIMIT, Math.trunc(limit)));
  return apiRequest<DeploymentsReleasesResponse>(`/deployments/releases?limit=${bounded}`, {
    signal,
  });
}

export async function getDeploymentHealth(
  forceRefresh = false,
  signal?: AbortSignal,
): Promise<DeploymentsHealthResponse> {
  const qs = forceRefresh ? "?force_refresh=true" : "";
  return apiRequest<DeploymentsHealthResponse>(`/deployments/health${qs}`, { signal });
}
