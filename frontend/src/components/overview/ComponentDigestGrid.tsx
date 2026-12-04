import { AlertTriangle, ArrowRight, ExternalLink, Plug } from "lucide-react";
import { Link } from "react-router-dom";
import type { SliceState } from "../../hooks/asyncSlice";
import type { ComponentHealthSnapshotResponse, HealthDetailsResponse } from "../../types/api";
import { formatLatencyMs, safeHttpUrl } from "../../utils/formatters";
import { HealthStatusBadge } from "../observability/HealthStatusBadge";
import { Badge } from "../ui/Badge";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";

interface ComponentDigestGridProps {
  health: SliceState<ComponentHealthSnapshotResponse>;
  details: SliceState<HealthDetailsResponse>;
}

export function ComponentDigestGrid({ health, details }: ComponentDigestGridProps) {
  const safeGrafanaUrl = health.data ? safeHttpUrl(health.data.grafana_public_url) : null;
  const capabilities = details.data?.capabilities ?? null;

  return (
    <Card className="space-y-5 p-5 sm:p-6">
      <div className="flex flex-col gap-3 border-b border-slate-800 pb-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="text-base font-semibold text-slate-100">
              Infrastructure & Integration Posture
            </h2>
            {health.data && <HealthStatusBadge status={health.data.overall_status} />}
          </div>
          <p className="text-xs text-slate-400">
            Component readiness digest and redacted server integration capabilities.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {safeGrafanaUrl && (
            <a
              href={safeGrafanaUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-h-9 items-center gap-1.5 rounded-md border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 transition-colors hover:bg-slate-700 hover:text-white"
            >
              <span>Open Grafana</span>
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
            </a>
          )}
          <Link
            to="/observability"
            className="inline-flex min-h-9 items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-indigo-300 transition-colors hover:bg-slate-800 hover:text-indigo-200"
          >
            <span>Inspect probes & time-series</span>
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Link>
        </div>
      </div>

      {details.error && (
        <ErrorAlert
          title={details.error.title}
          message={`Integration capability flags unavailable: ${details.error.message}`}
          code={details.error.code}
          requestId={details.error.requestId}
        />
      )}

      {capabilities && (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-slate-800 bg-slate-950/60 px-3.5 py-2.5 text-xs">
          <span className="flex items-center gap-1.5 font-medium text-slate-300">
            <Plug className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
            <span>Configured capabilities:</span>
          </span>
          <Badge variant={capabilities.prometheus_configured ? "success" : "neutral"}>
            Prometheus: {capabilities.prometheus_configured ? "Configured" : "Not configured"}
          </Badge>
          <Badge variant={capabilities.gemini_configured ? "success" : "neutral"}>
            Gemini: {capabilities.gemini_configured ? "Configured" : "Not configured"}
          </Badge>
          <Badge variant={capabilities.github_configured ? "success" : "neutral"}>
            GitHub: {capabilities.github_configured ? "Configured" : "Not configured"}
          </Badge>
        </div>
      )}

      {health.data?.target_duplication_warning && (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-md border border-amber-500/40 bg-amber-950/30 p-3 text-xs text-amber-200"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
          <span>{health.data.target_duplication_warning}</span>
        </div>
      )}

      {health.loading && !health.data ? (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      ) : !health.data ? null : health.data.components.length === 0 ? (
        <EmptyState
          title="No component health probes reported"
          description="The backend returned an empty component list."
        />
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {health.data.components.map((component) => (
            <li
              key={component.key}
              className="flex flex-col justify-between gap-2.5 rounded-md border border-slate-800 bg-slate-950/60 p-3.5 text-xs"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate font-semibold text-slate-100">{component.name}</p>
                  <p className="font-mono text-[11px] text-slate-500">{component.key}</p>
                </div>
                <HealthStatusBadge status={component.status} />
              </div>

              <div className="space-y-1 text-slate-400">
                <p className="line-clamp-2 text-slate-300">{component.detail}</p>
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1 font-mono text-[11px]">
                  <span>
                    Latency: {formatLatencyMs(component.latency_ms, "Unavailable")}
                  </span>
                  {component.model && (
                    <span className="text-indigo-300">Model: {component.model}</span>
                  )}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
