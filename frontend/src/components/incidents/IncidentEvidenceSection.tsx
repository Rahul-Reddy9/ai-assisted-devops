import { ChevronLeft, ChevronRight, FileText, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import type { SliceState } from "../../hooks/asyncSlice";
import type { IncidentEvidenceResponse } from "../../types/api";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";

interface IncidentEvidenceSectionProps {
  evidence: SliceState<IncidentEvidenceResponse>;
  limit: number;
  offset: number;
  onOffsetChange: (offset: number) => void;
  onRetry: () => void;
}

function formatSafeRecord(record: Record<string, unknown>): string {
  try {
    return JSON.stringify(record, null, 2);
  } catch {
    return String(record);
  }
}

export function IncidentEvidenceSection({
  evidence,
  limit,
  offset,
  onOffsetChange,
  onRetry,
}: IncidentEvidenceSectionProps) {
  const data = evidence.data;
  const total = data?.total ?? 0;
  const catalogCount = data?.catalog_entries.length ?? 0;
  const settledOffset = data?.offset ?? offset;
  const hasPrev = settledOffset > 0;
  const hasNext = catalogCount > 0 && settledOffset + catalogCount < total;
  const isCatalogOutOfRange = total > 0 && settledOffset >= total;
  const [recoveringFirstPage, setRecoveringFirstPage] = useState(false);

  useEffect(() => {
    if (!evidence.loading) {
      setRecoveringFirstPage(false);
    }
  }, [evidence.loading]);

  const outOfRangeLoadingText = recoveringFirstPage
    ? "Loading first evidence page…"
    : "Refreshing current evidence page…";

  return (
    <Card className="space-y-4 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-base font-semibold text-slate-100">Sanitized Evidence</h2>
          {data && (
            <Badge variant="neutral">
              {total} catalog {total === 1 ? "entry" : "entries"}
            </Badge>
          )}
          {evidence.loading && data && (
            <span role="status" aria-live="polite" className="text-xs text-slate-400">
              Loading page…
            </span>
          )}
        </div>
        <Button variant="ghost" disabled={evidence.loading} onClick={onRetry}>
          <RefreshCw
            className={evidence.loading ? "h-4 w-4 animate-spin" : "h-4 w-4"}
            aria-hidden="true"
          />
          <span>Refresh evidence</span>
        </Button>
      </div>

      {evidence.error && (
        <div className="space-y-3">
          <ErrorAlert
            title={evidence.error.title}
            message={evidence.error.message}
            code={evidence.error.code}
            requestId={evidence.error.requestId}
          />
          <Button variant="secondary" onClick={onRetry}>
            Retry evidence load
          </Button>
        </div>
      )}

      {evidence.loading && !data ? (
        <div role="status" aria-live="polite" aria-label="Loading evidence" className="space-y-2.5">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
      ) : data && !data.has_evidence ? (
        <EmptyState
          icon={<FileText className="h-6 w-6 text-slate-400" aria-hidden="true" />}
          title="No correlated evidence attached"
          description="This incident currently has no catalog entries, sanitized log snippets, or telemetry snapshots."
        />
      ) : data ? (
        <div className="space-y-5">
          {/* Paginated Evidence Catalog */}
          <div className="space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-medium text-slate-200">Evidence Catalog</h3>
              {!evidence.error && catalogCount > 0 && total > 0 && (
                <span className="font-mono text-xs text-slate-400">
                  Showing {settledOffset + 1}–{settledOffset + catalogCount} of {total}
                </span>
              )}
            </div>

            {data.catalog_entries.length === 0 ? (
              <div className="space-y-2">
                <p className="text-xs text-slate-400">
                  {isCatalogOutOfRange
                    ? evidence.loading
                      ? outOfRangeLoadingText
                      : `Evidence page offset ${settledOffset} exceeds ${total} catalog entries.`
                    : "No catalog entries on this page."}
                </p>
                {isCatalogOutOfRange && (
                  <Button
                    variant="secondary"
                    disabled={evidence.loading}
                    onClick={() => {
                      setRecoveringFirstPage(true);
                      onOffsetChange(0);
                    }}
                  >
                    Go to first evidence page
                  </Button>
                )}
              </div>
            ) : (
              <ul className="space-y-2">
                {data.catalog_entries.map((entry) => (
                  <li
                    key={entry.evidence_id}
                    className="rounded-md border border-slate-800 bg-slate-950/70 p-3 text-xs"
                  >
                    <p className="font-mono font-semibold text-indigo-300">{entry.evidence_id}</p>
                    <p className="mt-1 whitespace-pre-wrap break-words text-slate-300">
                      {entry.summary}
                    </p>
                  </li>
                ))}
              </ul>
            )}

            {!evidence.error && data && catalogCount > 0 && (total > limit || hasPrev || hasNext) ? (
              <div className="flex items-center justify-end gap-2 pt-1">
                <Button
                  variant="secondary"
                  disabled={!hasPrev || evidence.loading}
                  onClick={() => onOffsetChange(Math.max(0, settledOffset - limit))}
                >
                  <ChevronLeft className="h-4 w-4" aria-hidden="true" />
                  <span>Previous page</span>
                </Button>
                <Button
                  variant="secondary"
                  disabled={!hasNext || evidence.loading}
                  onClick={() => onOffsetChange(settledOffset + limit)}
                >
                  <span>Next page</span>
                  <ChevronRight className="h-4 w-4" aria-hidden="true" />
                </Button>
              </div>
            ) : null}
          </div>

          {settledOffset > 0 && (
            <p className="rounded border border-slate-800 bg-slate-950/50 px-3 py-2 text-xs text-slate-400">
              Telemetry snapshots (log snippets, metric anomalies, container states, Kubernetes
              events, and probe failures) are returned on the first evidence page (offset 0).
            </p>
          )}

          {/* Sanitized Log Snippets */}
          {data.log_snippets.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-200">Sanitized Log Snippets</h3>
              <pre className="max-h-60 overflow-x-auto rounded-md border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-slate-200">
                {data.log_snippets.join("\n")}
              </pre>
            </div>
          )}

          {/* Metric Anomalies */}
          {Object.keys(data.metric_anomalies).length > 0 && (
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-200">Metric Anomalies</h3>
              <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {Object.entries(data.metric_anomalies).map(([metric, val]) => (
                  <div
                    key={metric}
                    className="rounded-md border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs"
                  >
                    <dt className="truncate font-mono text-slate-400">{metric}</dt>
                    <dd className="mt-0.5 font-mono text-sm font-semibold text-amber-300">
                      {val}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          )}

          {/* Container States / K8s Events / Probe Failures */}
          {data.container_states.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-200">Container States</h3>
              <div className="space-y-2">
                {data.container_states.map((item, idx) => (
                  <pre
                    key={idx}
                    className="overflow-x-auto rounded-md border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-slate-300"
                  >
                    {formatSafeRecord(item)}
                  </pre>
                ))}
              </div>
            </div>
          )}

          {data.k8s_events.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-200">Kubernetes Events</h3>
              <div className="space-y-2">
                {data.k8s_events.map((item, idx) => (
                  <pre
                    key={idx}
                    className="overflow-x-auto rounded-md border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-slate-300"
                  >
                    {formatSafeRecord(item)}
                  </pre>
                ))}
              </div>
            </div>
          )}

          {data.probe_failures.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-sm font-medium text-slate-200">Probe Failures</h3>
              <div className="space-y-2">
                {data.probe_failures.map((item, idx) => (
                  <pre
                    key={idx}
                    className="overflow-x-auto rounded-md border border-slate-800 bg-slate-950 p-3 font-mono text-xs text-slate-300"
                  >
                    {formatSafeRecord(item)}
                  </pre>
                ))}
              </div>
            </div>
          )}
        </div>
      ) : null}
    </Card>
  );
}
