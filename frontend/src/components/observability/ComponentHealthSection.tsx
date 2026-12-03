import { AlertTriangle, ExternalLink, Server } from "lucide-react";
import type { ComponentHealthSnapshotResponse } from "../../types/api";
import { formatLatencyMs, formatTimestampWithDate, safeHttpUrl } from "../../utils/formatters";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";
import { HealthStatusBadge } from "./HealthStatusBadge";

interface ComponentHealthSectionProps {
  data: ComponentHealthSnapshotResponse | null;
  loading: boolean;
  error: {
    title: string;
    message: string;
    code: string | null;
    requestId: string | null;
  } | null;
  compact?: boolean;
}

export function ComponentHealthSection({
  data,
  loading,
  error,
  compact = false,
}: ComponentHealthSectionProps) {
  if (loading && !data) {
    return (
      <Card className="space-y-4 p-5">
        <div className="flex items-center justify-between">
          <Skeleton className="h-5 w-48" />
          <Skeleton className="h-6 w-24" />
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      </Card>
    );
  }

  const safeGrafanaUrl = data ? safeHttpUrl(data.grafana_public_url) : null;
  const readinessEntries = data ? Object.entries(data.readiness.checks) : [];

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
                <h2 className="text-base font-semibold text-slate-100">Component Health</h2>
                <HealthStatusBadge status={data.overall_status} />
              </div>
              <p className="text-xs text-slate-400">
                Overall platform health · Last checked{" "}
                <span className="font-mono text-slate-300">
                  {formatTimestampWithDate(data.checked_at)}
                </span>
                {" · "}
                Readiness HTTP{" "}
                <span className="font-mono text-slate-300">{data.readiness_status_code}</span> (
                {data.readiness.status})
              </p>
            </div>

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
          </div>

          {data.target_duplication_warning && (
            <div
              role="status"
              className="flex items-start gap-2.5 rounded-md border border-amber-500/40 bg-amber-950/30 p-3 text-xs text-amber-200"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
              <span>{data.target_duplication_warning}</span>
            </div>
          )}

          {data.components.length === 0 ? (
            <EmptyState
              icon={<Server className="h-5 w-5" aria-hidden="true" />}
              title="No component health probes reported"
              description="The backend returned an empty component list."
            />
          ) : (
            <div
              tabIndex={0}
              role="region"
              aria-labelledby="component-health-table-caption"
              className="overflow-x-auto rounded-md border border-slate-800"
            >
              <table className="w-full min-w-[640px] border-collapse text-left text-sm">
                <caption id="component-health-table-caption" className="sr-only">
                  Platform component health status, latency, model metadata, and probe details
                </caption>
                <thead className="bg-slate-950/80 text-xs font-medium uppercase tracking-wider text-slate-400">
                  <tr>
                    <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                      Component
                    </th>
                    <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                      Status
                    </th>
                    <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                      Latency
                    </th>
                    <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                      Last Checked
                    </th>
                    <th scope="col" className="border-b border-slate-800 px-3.5 py-2.5">
                      Details
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80 text-xs sm:text-sm">
                  {data.components.map((component) => (
                    <tr key={component.key} className="hover:bg-slate-800/30">
                      <th scope="row" className="px-3.5 py-3 font-medium text-slate-100">
                        <div>{component.name}</div>
                        <div className="font-mono text-[11px] font-normal text-slate-500">
                          {component.key}
                          {!component.configured ? " · unconfigured" : ""}
                        </div>
                      </th>
                      <td className="px-3.5 py-3">
                        <HealthStatusBadge status={component.status} />
                      </td>
                      <td className="px-3.5 py-3 font-mono text-xs text-slate-300">
                        {formatLatencyMs(component.latency_ms, "Unavailable")}
                      </td>
                      <td className="px-3.5 py-3 font-mono text-xs text-slate-400">
                        {formatTimestampWithDate(component.checked_at)}
                      </td>
                      <td className="px-3.5 py-3 text-slate-300">
                        <p>{component.detail}</p>
                        {component.model && (
                          <p className="mt-1 font-mono text-[11px] text-indigo-300">
                            Model: {component.model}
                          </p>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {!compact && data.prometheus_targets.length > 0 && (
            <div className="space-y-2.5 pt-1">
              <h3 className="text-sm font-semibold text-slate-200">
                Prometheus Active Scrape Targets ({data.prometheus_targets.length})
              </h3>
              <div
                tabIndex={0}
                role="region"
                aria-labelledby="prom-targets-caption"
                className="overflow-x-auto rounded-md border border-slate-800"
              >
                <table className="w-full min-w-[600px] border-collapse text-left text-xs">
                  <caption id="prom-targets-caption" className="sr-only">
                    Active Prometheus scrape target health and last scrape status
                  </caption>
                  <thead className="bg-slate-950/80 uppercase tracking-wider text-slate-400">
                    <tr>
                      <th scope="col" className="border-b border-slate-800 px-3 py-2">
                        Job
                      </th>
                      <th scope="col" className="border-b border-slate-800 px-3 py-2">
                        Instance
                      </th>
                      <th scope="col" className="border-b border-slate-800 px-3 py-2">
                        Health
                      </th>
                      <th scope="col" className="border-b border-slate-800 px-3 py-2">
                        Last Scrape
                      </th>
                      <th scope="col" className="border-b border-slate-800 px-3 py-2">
                        Error / Endpoint
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/80">
                    {data.prometheus_targets.map((target, idx) => (
                      <tr key={`${target.job}-${target.instance}-${idx}`}>
                        <th scope="row" className="px-3 py-2 font-mono font-medium text-slate-200">
                          {target.job || "—"}
                        </th>
                        <td className="px-3 py-2 font-mono text-slate-300">
                          {target.instance || "—"}
                        </td>
                        <td className="px-3 py-2">
                          <HealthStatusBadge status={target.health} />
                        </td>
                        <td className="px-3 py-2 font-mono text-slate-400">
                          {formatTimestampWithDate(target.last_scrape, "Never")}
                        </td>
                        <td className="px-3 py-2 text-slate-300">
                          {target.last_error ? (
                            <span className="text-rose-300">{target.last_error}</span>
                          ) : (
                            <span className="font-mono text-slate-400">
                              {target.scrape_url ?? "—"}
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {!compact && readinessEntries.length > 0 && (
            <div className="space-y-2 pt-1">
              <h3 className="text-sm font-semibold text-slate-200">Runtime Readiness Checks</h3>
              <ul className="grid gap-2.5 sm:grid-cols-2">
                {readinessEntries.map(([checkKey, check]) => (
                  <li
                    key={checkKey}
                    className="flex items-start justify-between gap-3 rounded-md border border-slate-800 bg-slate-950/60 px-3.5 py-2.5 text-xs"
                  >
                    <div className="min-w-0 space-y-0.5">
                      <p className="font-mono font-medium text-slate-200">{checkKey}</p>
                      <p className="text-slate-400">{check.message}</p>
                    </div>
                    <HealthStatusBadge status={check.status} />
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
