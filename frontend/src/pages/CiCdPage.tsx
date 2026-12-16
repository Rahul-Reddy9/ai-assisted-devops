import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { DeploymentStatusBadge } from "../components/deployments/DeploymentStatusBadge";
import { ReleaseAndContainerPanel } from "../components/deployments/ReleaseAndContainerPanel";
import { RuntimeHealthPanel } from "../components/deployments/RuntimeHealthPanel";
import { WorkflowRunsPanel } from "../components/deployments/WorkflowRunsPanel";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { Card } from "../components/ui/Card";
import { ErrorAlert } from "../components/ui/ErrorAlert";
import { PageHeader } from "../components/ui/PageHeader";
import { Skeleton } from "../components/ui/Skeleton";
import { useAuth } from "../hooks/useAuth";
import {
  DEPLOYMENTS_MAX_WORKFLOW_LIMIT,
  getDeploymentHealth,
  getDeploymentReleases,
  getDeploymentsOverview,
  getDeploymentWorkflows,
} from "../services/deploymentsApi";
import type {
  DeploymentsHealthResponse,
  DeploymentsOverviewResponse,
  DeploymentsReleasesResponse,
  DeploymentsWorkflowsResponse,
} from "../types/api";
import { formatApiErrorMessage } from "../utils/errors";
import { formatTimestamp } from "../utils/formatters";
import { hasPermission } from "../utils/permissions";

export function CiCdPage() {
  const { session } = useAuth();
  const user = session?.user ?? null;
  const canRead = hasPermission(user, "deployments:read");

  const [overview, setOverview] = useState<DeploymentsOverviewResponse | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [overviewError, setOverviewError] = useState<unknown>(null);

  const [workflows, setWorkflows] = useState<DeploymentsWorkflowsResponse | null>(null);
  const [workflowsLoading, setWorkflowsLoading] = useState(true);
  const [workflowsError, setWorkflowsError] = useState<unknown>(null);
  const [branchFilter, setBranchFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [workflowLimit, setWorkflowLimit] = useState(10);

  const [releases, setReleases] = useState<DeploymentsReleasesResponse | null>(null);
  const [releasesLoading, setReleasesLoading] = useState(true);
  const [releasesError, setReleasesError] = useState<unknown>(null);

  const [health, setHealth] = useState<DeploymentsHealthResponse | null>(null);
  const [healthLoading, setHealthLoading] = useState(true);
  const [healthError, setHealthError] = useState<unknown>(null);

  const [lastUpdated, setLastUpdated] = useState<string | null>(null);

  const seqRef = useRef({ overview: 0, workflows: 0, releases: 0, health: 0 });

  const loadOverview = useCallback(
    async (signal?: AbortSignal) => {
      if (!canRead) {
        setOverviewLoading(false);
        return;
      }
      const seq = ++seqRef.current.overview;
      setOverviewLoading(true);
      setOverviewError(null);
      try {
        const res = await getDeploymentsOverview(5, signal);
        if (seq === seqRef.current.overview) {
          setOverview(res);
          setLastUpdated(new Date().toISOString());
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (seq === seqRef.current.overview) setOverviewError(err);
      } finally {
        if (seq === seqRef.current.overview) setOverviewLoading(false);
      }
    },
    [canRead],
  );

  const loadWorkflows = useCallback(
    async (
      params: { limit?: number; branch?: string; status?: string } = {},
      signal?: AbortSignal,
    ) => {
      if (!canRead) {
        setWorkflowsLoading(false);
        return;
      }
      const seq = ++seqRef.current.workflows;
      setWorkflowsLoading(true);
      setWorkflowsError(null);
      try {
        const res = await getDeploymentWorkflows(
          {
            limit: params.limit ?? workflowLimit,
            branch: params.branch ?? (branchFilter || undefined),
            status: params.status ?? (statusFilter || undefined),
          },
          signal,
        );
        if (seq === seqRef.current.workflows) {
          setWorkflows(res);
          setLastUpdated(new Date().toISOString());
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (seq === seqRef.current.workflows) setWorkflowsError(err);
      } finally {
        if (seq === seqRef.current.workflows) setWorkflowsLoading(false);
      }
    },
    [branchFilter, canRead, statusFilter, workflowLimit],
  );

  const loadReleases = useCallback(
    async (signal?: AbortSignal) => {
      if (!canRead) {
        setReleasesLoading(false);
        return;
      }
      const seq = ++seqRef.current.releases;
      setReleasesLoading(true);
      setReleasesError(null);
      try {
        const res = await getDeploymentReleases(10, signal);
        if (seq === seqRef.current.releases) {
          setReleases(res);
          setLastUpdated(new Date().toISOString());
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (seq === seqRef.current.releases) setReleasesError(err);
      } finally {
        if (seq === seqRef.current.releases) setReleasesLoading(false);
      }
    },
    [canRead],
  );

  const loadHealth = useCallback(
    async (forceRefresh = false, signal?: AbortSignal) => {
      if (!canRead) {
        setHealthLoading(false);
        return;
      }
      const seq = ++seqRef.current.health;
      setHealthLoading(true);
      setHealthError(null);
      try {
        const res = await getDeploymentHealth(forceRefresh, signal);
        if (seq === seqRef.current.health) {
          setHealth(res);
          setLastUpdated(new Date().toISOString());
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (seq === seqRef.current.health) setHealthError(err);
      } finally {
        if (seq === seqRef.current.health) setHealthLoading(false);
      }
    },
    [canRead],
  );

  const refreshAll = useCallback(
    (signal?: AbortSignal) => {
      void Promise.allSettled([
        loadOverview(signal),
        loadWorkflows({}, signal),
        loadReleases(signal),
        loadHealth(false, signal),
      ]);
    },
    [loadHealth, loadOverview, loadReleases, loadWorkflows],
  );

  useEffect(() => {
    const controller = new AbortController();
    refreshAll(controller.signal);
    return () => controller.abort();
  }, [refreshAll]);

  if (!canRead) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="CI/CD"
          description="Read-only GitHub Actions workflow runs, published releases, and runtime readiness."
        />
        <ErrorAlert
          title="Insufficient permissions"
          message="Your account does not include the deployments:read permission required to view CI/CD and release visibility."
        />
      </div>
    );
  }

  const anyLoading = overviewLoading || workflowsLoading || releasesLoading || healthLoading;
  const latestWf = overview?.recent_workflows[0] ?? null;

  return (
    <div className="space-y-6">
      <PageHeader
        title="CI/CD"
        description="Read-only workflow history, published releases, container metadata, and runtime health."
        badge={<Badge variant="neutral">Read-only</Badge>}
        actions={
          <div className="flex flex-wrap items-center gap-3">
            {lastUpdated ? (
              <span className="text-xs text-slate-400">
                Updated {formatTimestamp(lastUpdated)}
              </span>
            ) : null}
            <Button variant="secondary" disabled={anyLoading} onClick={() => refreshAll()}>
              <RefreshCw
                className={anyLoading ? "h-4 w-4 animate-spin" : "h-4 w-4"}
                aria-hidden="true"
              />
              <span>Refresh</span>
            </Button>
          </div>
        }
      />

      {overviewError ? (
        <div className="space-y-2">
          <ErrorAlert {...formatApiErrorMessage(overviewError)} title="Failed to load CI/CD overview" />
          <Button variant="secondary" onClick={() => void loadOverview()}>
            Retry Overview
          </Button>
        </div>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Card className="p-4">
            <p className="text-xs text-slate-400">Workflow Activity</p>
            {overviewLoading && !overview ? (
              <Skeleton className="mt-2 h-7 w-24" />
            ) : latestWf ? (
              <div className="mt-1 space-y-1">
                <div className="flex items-center gap-2">
                  <span className="truncate text-sm font-semibold text-slate-100">
                    {latestWf.name}
                  </span>
                  <DeploymentStatusBadge status={latestWf.status} conclusion={latestWf.conclusion} />
                </div>
                <p className="font-mono text-xs text-slate-400">
                  {overview?.recent_workflows.length} recent runs
                </p>
              </div>
            ) : (
              <p className="mt-1 text-sm text-slate-300">No workflow runs</p>
            )}
          </Card>

          <Card className="p-4">
            <p className="text-xs text-slate-400">Latest Published Release</p>
            {overviewLoading && !overview ? (
              <Skeleton className="mt-2 h-7 w-24" />
            ) : overview?.latest_release ? (
              <div className="mt-1 space-y-1">
                <p className="font-mono text-lg font-semibold text-slate-100">
                  {overview.latest_release.tag_name}
                </p>
                <p className="truncate text-xs text-slate-400">{overview.latest_release.name}</p>
              </div>
            ) : (
              <p className="mt-1 text-sm text-slate-300">Unavailable</p>
            )}
          </Card>

          <Card className="p-4">
            <p className="text-xs text-slate-400">Runtime Health</p>
            {healthLoading && !health ? (
              <Skeleton className="mt-2 h-7 w-20" />
            ) : health ? (
              <div className="mt-1 space-y-1">
                <DeploymentStatusBadge status={health.overall_status} />
                <p className="text-xs text-slate-400">
                  {health.components.length} components probed
                </p>
              </div>
            ) : (
              <p className="mt-1 text-sm text-slate-300">Unavailable</p>
            )}
          </Card>

          <Card className="p-4">
            <p className="text-xs text-slate-400">Repository & Source</p>
            {overviewLoading && !overview ? (
              <Skeleton className="mt-2 h-7 w-28" />
            ) : (
              <div className="mt-1 space-y-1">
                <Badge variant={overview?.source === "github_api" ? "success" : "neutral"}>
                  {overview?.source || "unavailable"}
                </Badge>
                <p className="truncate font-mono text-xs text-slate-400">
                  {overview?.runtime.github_repository || "Not configured"}
                </p>
              </div>
            )}
          </Card>
        </div>
      )}

      <WorkflowRunsPanel
        data={workflows}
        loading={workflowsLoading}
        error={workflowsError}
        branch={branchFilter}
        status={statusFilter}
        limit={workflowLimit}
        onApplyFilters={(nextBranch, nextStatus) => {
          setBranchFilter(nextBranch);
          setStatusFilter(nextStatus);
          setWorkflowLimit(10);
          void loadWorkflows({ limit: 10, branch: nextBranch, status: nextStatus });
        }}
        onClearFilters={() => {
          setBranchFilter("");
          setStatusFilter("");
          setWorkflowLimit(10);
          void loadWorkflows({ limit: 10, branch: "", status: "" });
        }}
        onLoadMore={() => {
          const nextLimit = Math.min(DEPLOYMENTS_MAX_WORKFLOW_LIMIT, workflowLimit + 10);
          setWorkflowLimit(nextLimit);
          void loadWorkflows({ limit: nextLimit });
        }}
        onRetry={() => void loadWorkflows()}
      />

      <ReleaseAndContainerPanel
        runtime={overview?.runtime ?? health?.runtime ?? null}
        releases={releases}
        loading={releasesLoading}
        error={releasesError}
        onRetry={() => void loadReleases()}
      />

      <RuntimeHealthPanel
        health={health}
        loading={healthLoading}
        error={healthError}
        onForceRefresh={() => void loadHealth(true)}
      />
    </div>
  );
}
