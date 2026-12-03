import { BarChart3, Info } from "lucide-react";
import { SUMMARY_WINDOWS } from "../../services/observabilityApi";
import type { MetricsSummaryResponse, SummaryWindow } from "../../types/api";
import {
  formatBytes,
  formatCount,
  formatDurationSeconds,
  formatPercent,
  formatTimestampWithDate,
  isFiniteNumber,
} from "../../utils/formatters";
import { Badge } from "../ui/Badge";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";

interface MetricsSummarySectionProps {
  data: MetricsSummaryResponse | null;
  window: SummaryWindow;
  onWindowChange?: (window: SummaryWindow) => void;
  loading: boolean;
  error: {
    title: string;
    message: string;
    code: string | null;
    requestId: string | null;
  } | null;
  compact?: boolean;
}

const SOURCE_LABELS: Record<MetricsSummaryResponse["source"], string> = {
  prometheus: "Prometheus",
  metrics_server: "MetricsServer",
  local_registry: "Local Registry",
};

function hasAnyPopulatedMetric(data: MetricsSummaryResponse): boolean {
  const candidates: Array<number | null> = [
    data.host.cpu_usage_percent,
    data.host.memory_used_bytes,
    data.host.memory_total_bytes,
    data.api_http.total_requests,
    data.api_http.error_requests_5xx,
    data.api_http.active_requests,
    data.api_http.error_rate_percent,
    data.api_http.avg_latency_seconds,
    data.api_http.p50_latency_seconds,
    data.api_http.p95_latency_seconds,
    data.engine.generation_requests_total,
    data.engine.generation_failures_total,
    data.engine.validation_warnings_total,
    data.engine.validation_errors_total,
    data.engine.log_anomalies_total,
    data.engine.active_incidents_total,
    data.engine.finops_operations_total,
  ];
  return candidates.some((val) => isFiniteNumber(val));
}

function MetricStatTile({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint?: string;
}) {
  const isUnavailable = value === "Unavailable";
  return (
    <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3.5">
      <dt className="text-xs font-medium text-slate-400">{label}</dt>
      <dd
        className={
          isUnavailable
            ? "mt-1.5 font-mono text-sm font-medium text-slate-500"
            : "mt-1.5 font-mono text-lg font-semibold text-slate-100"
        }
      >
        {value}
      </dd>
      {hint && <p className="mt-1 text-[11px] text-slate-400">{hint}</p>}
    </div>
  );
}

export function MetricsSummarySection({
  data,
  window,
  onWindowChange,
  loading,
  error,
  compact = false,
}: MetricsSummarySectionProps) {
  if (loading && !data) {
    return (
      <Card className="space-y-4 p-5">
        <div className="flex items-center justify-between">
          <Skeleton className="h-5 w-44" />
          <Skeleton className="h-9 w-32" />
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Skeleton className="h-20 w-full" />
          <Skeleton className="h-20 w-full" />
          <Skeleton className="h-20 w-full" />
          <Skeleton className="h-20 w-full" />
        </div>
      </Card>
    );
  }

  const allMetricsNull = data ? !hasAnyPopulatedMetric(data) : false;
  const unavailableReasons = data ? Object.entries(data.unavailable_reasons) : [];
  const memoryPercent =
    data &&
    isFiniteNumber(data.host.memory_used_bytes) &&
    isFiniteNumber(data.host.memory_total_bytes) &&
    data.host.memory_total_bytes > 0
      ? (data.host.memory_used_bytes / data.host.memory_total_bytes) * 100
      : null;

  return (
    <div className="space-y-4">
      {error && (
        <ErrorAlert
          title={error.title}
          message={error.message}
          code={error.code}
          requestId={error.requestId}
        />
      )}

      {data && (
        <Card className="space-y-5 p-5 sm:p-6">
          <div className="flex flex-col gap-3 border-b border-slate-800 pb-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2.5">
                <h2 className="text-base font-semibold text-slate-100">Metrics Summary</h2>
                <Badge variant={data.prometheus_available ? "success" : "warning"}>
                  Source: {SOURCE_LABELS[data.source]}
                </Badge>
                <Badge variant="neutral">Counters: {data.counter_semantics}</Badge>
              </div>
              <p className="text-xs text-slate-400">
                Collected{" "}
                <span className="font-mono text-slate-300">
                  {formatTimestampWithDate(data.collected_at)}
                </span>
                {" · "}
                Window <span className="font-mono text-slate-300">{data.window}</span>
                {data.rate_window && (
                  <>
                    {" · "}Quantile rate lookback{" "}
                    <span className="font-mono text-slate-300">{data.rate_window}</span>
                  </>
                )}
              </p>
            </div>

            {onWindowChange && (
              <div className="flex items-center gap-2">
                <label htmlFor="summary-window-select" className="text-xs font-medium text-slate-300">
                  Summary window
                </label>
                <select
                  id="summary-window-select"
                  value={window}
                  onChange={(event) => onWindowChange(event.target.value as SummaryWindow)}
                  className="min-h-9 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-medium text-slate-100 focus:border-indigo-500"
                >
                  {SUMMARY_WINDOWS.map((win) => (
                    <option key={win} value={win}>
                      {win}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>

          {!data.prometheus_available && (
            <div
              role="status"
              className="flex items-start gap-2.5 rounded-md border border-amber-500/40 bg-amber-950/30 p-3 text-xs text-amber-100"
            >
              <Info className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
              <div className="space-y-1">
                <p className="font-medium">
                  Prometheus unavailable — showing {SOURCE_LABELS[data.source]} telemetry.
                </p>
                {data.unavailable_reasons.prometheus && (
                  <p className="text-amber-200/90">{data.unavailable_reasons.prometheus}</p>
                )}
              </div>
            </div>
          )}

          {allMetricsNull ? (
            <EmptyState
              icon={<BarChart3 className="h-5 w-5" aria-hidden="true" />}
              title="Metrics have not been populated yet"
              description="No host, HTTP, or engine telemetry samples are available from the active metrics source yet."
            />
          ) : (
            <div className="space-y-5">
              <div className="space-y-2.5">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  API HTTP Telemetry
                </h3>
                <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  <MetricStatTile
                    label="Total Requests"
                    value={formatCount(data.api_http.total_requests)}
                    hint={
                      data.api_http.total_requests === 0
                        ? "No HTTP requests recorded yet (cumulative)"
                        : "Cumulative total requests"
                    }
                  />
                  <MetricStatTile
                    label="Active Requests"
                    value={formatCount(data.api_http.active_requests)}
                    hint="In-flight requests"
                  />
                  <MetricStatTile
                    label="5xx Errors"
                    value={formatCount(data.api_http.error_requests_5xx)}
                    hint="Cumulative 5xx responses"
                  />
                  <MetricStatTile
                    label="Error Rate"
                    value={formatPercent(data.api_http.error_rate_percent)}
                    hint={data.unavailable_reasons.api_error_rate ?? "5xx share of total requests"}
                  />
                  <MetricStatTile
                    label="Avg Latency"
                    value={formatDurationSeconds(data.api_http.avg_latency_seconds)}
                    hint={data.unavailable_reasons.api_latency ?? "Cumulative mean duration"}
                  />
                  <MetricStatTile
                    label="Latency p50"
                    value={formatDurationSeconds(data.api_http.p50_latency_seconds)}
                    hint={
                      data.api_http.p50_latency_seconds === null
                        ? data.unavailable_reasons.api_quantiles ?? "Requires Prometheus quantiles"
                        : `Median over ${data.rate_window ?? data.window}`
                    }
                  />
                  <MetricStatTile
                    label="Latency p95"
                    value={formatDurationSeconds(data.api_http.p95_latency_seconds)}
                    hint={
                      data.api_http.p95_latency_seconds === null
                        ? data.unavailable_reasons.api_quantiles ?? "Requires Prometheus quantiles"
                        : `95th percentile over ${data.rate_window ?? data.window}`
                    }
                  />
                </dl>
              </div>

              <div className="space-y-2.5">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Host Resources
                </h3>
                <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  <MetricStatTile
                    label="Host CPU Usage"
                    value={formatPercent(data.host.cpu_usage_percent)}
                    hint={data.unavailable_reasons.host_cpu ?? "Percent utilization"}
                  />
                  <MetricStatTile
                    label="Memory Used"
                    value={formatBytes(data.host.memory_used_bytes)}
                    hint={
                      memoryPercent !== null
                        ? `${formatPercent(memoryPercent)} of total host memory`
                        : data.unavailable_reasons.host_memory ?? "Resident memory bytes"
                    }
                  />
                  <MetricStatTile
                    label="Memory Total"
                    value={formatBytes(data.host.memory_total_bytes)}
                    hint="Physical host memory capacity"
                  />
                </dl>
              </div>

              {!compact && (
                <div className="space-y-2.5">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                    DevOps AI Engine Telemetry
                  </h3>
                  <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                    <MetricStatTile
                      label="Generation Requests"
                      value={formatCount(data.engine.generation_requests_total)}
                      hint="Cumulative ops"
                    />
                    <MetricStatTile
                      label="Generation Failures"
                      value={formatCount(data.engine.generation_failures_total)}
                      hint="Cumulative failed ops"
                    />
                    <MetricStatTile
                      label="Validation Warnings"
                      value={formatCount(data.engine.validation_warnings_total)}
                      hint="Cumulative warnings"
                    />
                    <MetricStatTile
                      label="Validation Errors"
                      value={formatCount(data.engine.validation_errors_total)}
                      hint="Cumulative errors"
                    />
                    <MetricStatTile
                      label="Log Anomalies"
                      value={formatCount(data.engine.log_anomalies_total)}
                      hint="Cumulative detected anomalies"
                    />
                    <MetricStatTile
                      label="Active Incidents"
                      value={formatCount(data.engine.active_incidents_total)}
                      hint="Unresolved incidents gauge"
                    />
                    <MetricStatTile
                      label="FinOps Operations"
                      value={formatCount(data.engine.finops_operations_total)}
                      hint="Cumulative analyses"
                    />
                  </dl>
                </div>
              )}
            </div>
          )}

          {!compact && unavailableReasons.length > 0 && (
            <div className="rounded-md border border-slate-800 bg-slate-950/50 p-3.5 text-xs text-slate-400">
              <p className="mb-1.5 font-medium text-slate-300">Telemetry Notes</p>
              <ul className="space-y-1">
                {unavailableReasons.map(([key, reason]) => (
                  <li key={key}>
                    <span className="font-mono text-slate-300">{key}</span>: {reason}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Card>
      )}
    </div>
  );
}
