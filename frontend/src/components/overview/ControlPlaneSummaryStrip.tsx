import { Activity, Clock, Cpu, Layers, Server } from "lucide-react";
import type { SliceState } from "../../hooks/asyncSlice";
import { SUMMARY_WINDOWS } from "../../services/observabilityApi";
import type {
  ComponentHealthSnapshotResponse,
  HealthDetailsResponse,
  JobListResponse,
  MetricsSummaryResponse,
  SummaryWindow,
  UserProfile,
} from "../../types/api";
import {
  formatBytes,
  formatCount,
  formatDurationSeconds,
  formatPercent,
  formatTimestampWithDate,
  formatUptimeSeconds,
  isFiniteNumber,
} from "../../utils/formatters";
import { HealthStatusBadge } from "../observability/HealthStatusBadge";
import { Badge } from "../ui/Badge";
import { Card } from "../ui/Card";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";

interface ControlPlaneSummaryStripProps {
  health: SliceState<ComponentHealthSnapshotResponse>;
  details: SliceState<HealthDetailsResponse>;
  summary: SliceState<MetricsSummaryResponse>;
  jobs: SliceState<JobListResponse>;
  summaryWindow: SummaryWindow;
  onSummaryWindowChange: (window: SummaryWindow) => void;
  user: UserProfile | null;
}

const SOURCE_LABELS: Record<MetricsSummaryResponse["source"], string> = {
  prometheus: "Prometheus",
  metrics_server: "MetricsServer",
  local_registry: "Local Registry",
};

export function ControlPlaneSummaryStrip({
  health,
  details,
  summary,
  jobs,
  summaryWindow,
  onSummaryWindowChange,
  user,
}: ControlPlaneSummaryStripProps) {
  const uptimeSeconds =
    details.data?.liveness.uptime_seconds ?? health.data?.liveness.uptime_seconds ?? null;

  const activeJobsInPage = jobs.data
    ? jobs.data.items.filter((item) => item.status === "queued" || item.status === "running").length
    : null;
  const failedJobsInPage = jobs.data
    ? jobs.data.items.filter((item) => item.status === "failed").length
    : null;

  return (
    <div className="space-y-3">
      {health.error && (
        <ErrorAlert
          title={health.error.title}
          message={`Platform posture unavailable: ${health.error.message}`}
          code={health.error.code}
          requestId={health.error.requestId}
        />
      )}
      {summary.error && (
        <ErrorAlert
          title={summary.error.title}
          message={`Metrics summary unavailable: ${summary.error.message}`}
          code={summary.error.code}
          requestId={summary.error.requestId}
        />
      )}

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        {/* Card 1: Control Plane Health & Readiness */}
        <Card className="flex flex-col justify-between gap-3 p-4">
          <div className="flex items-start justify-between gap-2">
            <div className="space-y-1">
              <p className="flex items-center gap-1.5 text-xs font-medium text-slate-400">
                <Server className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
                <span>Platform Posture</span>
              </p>
              {health.loading && !health.data ? (
                <Skeleton className="h-6 w-28" />
              ) : health.data ? (
                <div className="pt-0.5">
                  <HealthStatusBadge status={health.data.overall_status} />
                </div>
              ) : (
                <p className="font-mono text-sm text-slate-500">Unavailable</p>
              )}
            </div>
            {health.data && (
              <Badge variant={health.data.readiness_status_code < 400 ? "success" : "danger"}>
                HTTP {health.data.readiness_status_code}
              </Badge>
            )}
          </div>

          <dl className="grid grid-cols-2 gap-2 border-t border-slate-800/80 pt-3 text-xs">
            <div>
              <dt className="text-slate-500">Uptime</dt>
              <dd className="mt-0.5 flex items-center gap-1 font-mono text-slate-200">
                <Clock className="h-3 w-3 text-slate-400" aria-hidden="true" />
                <span>{formatUptimeSeconds(uptimeSeconds)}</span>
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Checked</dt>
              <dd className="mt-0.5 font-mono text-slate-300">
                {health.data ? formatTimestampWithDate(health.data.checked_at) : "Unavailable"}
              </dd>
            </div>
          </dl>
        </Card>

        {/* Card 2: API HTTP Traffic */}
        <Card className="flex flex-col justify-between gap-3 p-4">
          <div className="flex items-start justify-between gap-2">
            <div className="space-y-1">
              <p className="flex items-center gap-1.5 text-xs font-medium text-slate-400">
                <Activity className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
                <span>API HTTP Summary</span>
              </p>
              {summary.loading && !summary.data ? (
                <Skeleton className="h-6 w-24" />
              ) : isFiniteNumber(summary.data?.api_http.total_requests) ? (
                <p className="font-mono text-xl font-semibold text-slate-100">
                  {formatCount(summary.data.api_http.total_requests)}{" "}
                  <span className="text-xs font-normal text-slate-400">req</span>
                </p>
              ) : (
                <p className="font-mono text-sm text-slate-500">Unavailable</p>
              )}
            </div>

            <div className="flex items-center gap-1.5">
              <label htmlFor="overview-summary-window" className="sr-only">
                Summary window
              </label>
              <select
                id="overview-summary-window"
                value={summaryWindow}
                onChange={(event) => onSummaryWindowChange(event.target.value as SummaryWindow)}
                className="min-h-8 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 focus:border-indigo-500"
              >
                {SUMMARY_WINDOWS.map((win) => (
                  <option key={win} value={win}>
                    {win}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <dl className="grid grid-cols-3 gap-2 border-t border-slate-800/80 pt-3 text-xs">
            <div>
              <dt className="text-slate-500">Error Rate</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {formatPercent(summary.data?.api_http.error_rate_percent)}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Active</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {formatCount(summary.data?.api_http.active_requests)}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Avg Latency</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {formatDurationSeconds(summary.data?.api_http.avg_latency_seconds)}
              </dd>
            </div>
          </dl>

          {summary.data && (
            <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px] text-slate-400">
              <Badge variant={summary.data.prometheus_available ? "success" : "warning"}>
                {SOURCE_LABELS[summary.data.source]}
              </Badge>
              {!summary.data.prometheus_available && (
                <span>Prometheus fallback active</span>
              )}
            </div>
          )}
        </Card>

        {/* Card 3: Host & Engine Snapshot */}
        <Card className="flex flex-col justify-between gap-3 p-4">
          <div className="space-y-1">
            <p className="flex items-center gap-1.5 text-xs font-medium text-slate-400">
              <Cpu className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
              <span>Host & Engine</span>
            </p>
            {summary.loading && !summary.data ? (
              <Skeleton className="h-6 w-28" />
            ) : isFiniteNumber(summary.data?.host.cpu_usage_percent) ? (
              <p className="font-mono text-xl font-semibold text-slate-100">
                {formatPercent(summary.data.host.cpu_usage_percent)}{" "}
                <span className="text-xs font-normal text-slate-400">CPU</span>
              </p>
            ) : (
              <p className="font-mono text-sm text-slate-500">Unavailable</p>
            )}
          </div>

          <dl className="grid grid-cols-3 gap-2 border-t border-slate-800/80 pt-3 text-xs">
            <div>
              <dt className="text-slate-500">Mem Used</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {formatBytes(summary.data?.host.memory_used_bytes)}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Incidents</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {formatCount(summary.data?.engine.active_incidents_total)}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Gen Ops</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {formatCount(summary.data?.engine.generation_requests_total)}
              </dd>
            </div>
          </dl>
        </Card>

        {/* Card 4: Background Jobs Summary */}
        <Card className="flex flex-col justify-between gap-3 p-4">
          <div className="flex items-start justify-between gap-2">
            <div className="space-y-1">
              <p className="flex items-center gap-1.5 text-xs font-medium text-slate-400">
                <Layers className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
                <span>Background Jobs</span>
              </p>
              {jobs.loading && !jobs.data ? (
                <Skeleton className="h-6 w-20" />
              ) : isFiniteNumber(jobs.data?.total) ? (
                <p className="font-mono text-xl font-semibold text-slate-100">
                  {formatCount(jobs.data.total)}{" "}
                  <span className="text-xs font-normal text-slate-400">total</span>
                </p>
              ) : (
                <p className="font-mono text-sm text-slate-500">Unavailable</p>
              )}
            </div>
            <Badge variant="neutral">
              {user?.role === "viewer" ? "Own jobs" : "All jobs"}
            </Badge>
          </div>

          <dl className="grid grid-cols-2 gap-2 border-t border-slate-800/80 pt-3 text-xs">
            <div>
              <dt className="text-slate-500">Queued / Running</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {formatCount(activeJobsInPage)}
              </dd>
            </div>
            <div>
              <dt className="text-slate-500">Failed (page)</dt>
              <dd className="mt-0.5 font-mono text-slate-200">
                {formatCount(failedJobsInPage)}
              </dd>
            </div>
          </dl>
        </Card>
      </div>
    </div>
  );
}
