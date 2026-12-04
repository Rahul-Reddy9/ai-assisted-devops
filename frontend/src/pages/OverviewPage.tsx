import { ArrowRight, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { ComponentDigestGrid } from "../components/overview/ComponentDigestGrid";
import { ControlPlaneSummaryStrip } from "../components/overview/ControlPlaneSummaryStrip";
import { JobsPanel } from "../components/overview/JobsPanel";
import { Button } from "../components/ui/Button";
import { PageHeader } from "../components/ui/PageHeader";
import { useAuth } from "../hooks/useAuth";
import { useOverviewDashboard } from "../hooks/useOverviewDashboard";
import { findNavRoute } from "../routes/navigation";
import { formatTimestampWithDate } from "../utils/formatters";

export function OverviewPage() {
  const meta = findNavRoute("/overview");
  const { session } = useAuth();
  const user = session?.user ?? null;

  const {
    health,
    details,
    summary,
    summaryWindow,
    setSummaryWindow,
    autoRefresh,
    setAutoRefresh,
    isRefreshing,
    lastRefreshedAt,
    manualRefresh,
    jobsState,
  } = useOverviewDashboard({ jobsLimit: 10 });

  return (
    <div className="space-y-6">
      <PageHeader
        title={meta?.label ?? "Overview"}
        description={
          meta?.shortDescription ??
          "Infrastructure status, readiness posture, and active control plane summary."
        }
        actions={
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="text-xs text-slate-400">
              {lastRefreshedAt
                ? `Last updated ${formatTimestampWithDate(lastRefreshedAt)}`
                : "Loading status…"}
            </span>
            <Button
              variant="ghost"
              aria-pressed={autoRefresh}
              onClick={() => setAutoRefresh((prev) => !prev)}
              className="border border-slate-800 text-xs"
            >
              {autoRefresh ? "Auto-refresh: 30s" : "Auto-refresh: Off"}
            </Button>
            <Button
              variant="secondary"
              isLoading={isRefreshing}
              onClick={() => void manualRefresh()}
              aria-label="Refresh overview telemetry"
              className="text-xs"
            >
              <RefreshCw
                className={isRefreshing ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
                aria-hidden="true"
              />
              <span>{isRefreshing ? "Refreshing..." : "Refresh"}</span>
            </Button>
            <Link
              to="/observability"
              className="inline-flex min-h-9 items-center gap-1.5 rounded-md border border-indigo-500/50 bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white transition-colors hover:bg-indigo-500"
            >
              <span>Full Observability</span>
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </div>
        }
      />

      <ControlPlaneSummaryStrip
        health={health}
        details={details}
        summary={summary}
        jobs={jobsState.jobs}
        summaryWindow={summaryWindow}
        onSummaryWindowChange={setSummaryWindow}
        user={user}
      />

      <ComponentDigestGrid health={health} details={details} />

      <JobsPanel
        jobs={jobsState.jobs}
        statusFilter={jobsState.statusFilter}
        onStatusFilterChange={jobsState.setStatusFilter}
        limit={jobsState.limit}
        offset={jobsState.offset}
        onOffsetChange={jobsState.setOffset}
        selectedJobId={jobsState.selectedJobId}
        detail={jobsState.detail}
        onSelectJob={jobsState.selectJob}
        onClearSelectedJob={jobsState.clearSelectedJob}
        cancellingJobId={jobsState.cancellingJobId}
        cancelNotice={jobsState.cancelNotice}
        cancelError={jobsState.cancelError}
        onCancelJob={(jobId) => void jobsState.cancelJobById(jobId)}
        user={user}
      />
    </div>
  );
}
