import { AlertTriangle, ChevronLeft, ChevronRight } from "lucide-react";
import { Link } from "react-router-dom";
import type { SliceState } from "../../hooks/asyncSlice";
import type { IncidentListResponse } from "../../types/api";
import { formatTimestampWithDate } from "../../utils/formatters";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import { EmptyState } from "../ui/EmptyState";
import { ErrorAlert } from "../ui/ErrorAlert";
import { Skeleton } from "../ui/Skeleton";
import { IncidentSeverityBadge, IncidentStatusBadge } from "./IncidentBadges";
import { CATEGORY_LABELS, SOURCE_LABELS } from "./incidentLabels";

interface IncidentTableProps {
  incidents: SliceState<IncidentListResponse>;
  limit: number;
  offset: number;
  searchQueryString: string;
  onLimitChange: (limit: number) => void;
  onOffsetChange: (offset: number) => void;
  onRetry: () => void;
  onResetFilters?: () => void;
  hasActiveFilters: boolean;
}

const BASE_PAGE_SIZES = [10, 20, 50, 100] as const;

export function IncidentTable({
  incidents,
  limit,
  offset,
  searchQueryString,
  onLimitChange,
  onOffsetChange,
  onRetry,
  onResetFilters,
  hasActiveFilters,
}: IncidentTableProps) {
  const items = incidents.data?.items ?? [];
  const total = incidents.data?.total ?? 0;
  const settledOffset = incidents.data?.offset ?? offset;
  const hasPrev = settledOffset > 0;
  const hasNext = items.length > 0 && settledOffset + items.length < total;
  const isOutOfRange =
    !incidents.error && incidents.data !== null && items.length === 0 && total > 0;
  const outOfRangeLoadingText =
    settledOffset === 0
      ? "Loading first page…"
      : offset === settledOffset
        ? "Refreshing current page…"
        : offset === 0
          ? "Loading first page…"
          : "Loading requested page…";
  const rangeStart = items.length === 0 ? 0 : settledOffset + 1;
  const rangeEnd = settledOffset + items.length;

  const pageSizeOptions: number[] = BASE_PAGE_SIZES.includes(limit as (typeof BASE_PAGE_SIZES)[number])
    ? [...BASE_PAGE_SIZES]
    : [...BASE_PAGE_SIZES, limit].sort((a, b) => a - b);

  const detailPathFor = (incidentId: string) =>
    `/incidents/${encodeURIComponent(incidentId)}`;

  return (
    <Card className="space-y-4 p-4 sm:p-6">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-base font-semibold text-slate-100">Incident Queue</h2>
          {incidents.data && (
            <Badge variant="neutral">
              {total} {total === 1 ? "incident" : "incidents"}
            </Badge>
          )}
          {incidents.loading && incidents.data && (
            <span role="status" aria-live="polite" className="text-xs text-slate-400">
              Updating…
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          <label htmlFor="incidents-page-size" className="text-xs text-slate-400">
            Per page
          </label>
          <select
            id="incidents-page-size"
            value={limit}
            onChange={(e) => onLimitChange(Number.parseInt(e.target.value, 10))}
            className="min-h-8 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 focus:border-indigo-500"
          >
            {pageSizeOptions.map((size) => (
              <option key={size} value={size}>
                {size}
              </option>
            ))}
          </select>
        </div>
      </div>

      {incidents.error && (
        <div className="space-y-3">
          <ErrorAlert
            title={incidents.error.title}
            message={incidents.error.message}
            code={incidents.error.code}
            requestId={incidents.error.requestId}
          />
          <div>
            <Button variant="secondary" onClick={onRetry}>
              Retry
            </Button>
          </div>
        </div>
      )}

      {incidents.loading && !incidents.data ? (
        <div role="status" aria-live="polite" aria-label="Loading incidents" className="space-y-3">
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
        </div>
      ) : isOutOfRange ? (
        <EmptyState
          icon={<AlertTriangle className="h-6 w-6 text-slate-400" aria-hidden="true" />}
          title="Page out of range"
          description={
            incidents.loading
              ? outOfRangeLoadingText
              : `Requested offset ${settledOffset} exceeds the ${total} matching incidents.`
          }
          action={
            <Button
              variant="secondary"
              disabled={incidents.loading}
              onClick={() => onOffsetChange(0)}
            >
              Go to first page
            </Button>
          }
        />
      ) : items.length === 0 && !incidents.error ? (
        <EmptyState
          icon={<AlertTriangle className="h-6 w-6 text-slate-400" aria-hidden="true" />}
          title={hasActiveFilters ? "No matching incidents" : "No incidents recorded"}
          description={
            hasActiveFilters
              ? "No operational incidents match the active filters or search terms."
              : "Detected and correlated incidents will appear here once ingested by the engine."
          }
          action={
            hasActiveFilters && onResetFilters ? (
              <Button variant="secondary" onClick={onResetFilters}>
                Clear filters
              </Button>
            ) : undefined
          }
        />
      ) : items.length > 0 ? (
        <>
          {/* Desktop table view */}
          <div className="hidden overflow-x-auto md:block">
            <table className="min-w-full divide-y divide-slate-800 text-left text-sm">
              <thead className="text-xs uppercase tracking-wide text-slate-400">
                <tr>
                  <th scope="col" className="pb-2.5 pr-4 font-medium">
                    Incident
                  </th>
                  <th scope="col" className="pb-2.5 pr-4 font-medium">
                    Severity
                  </th>
                  <th scope="col" className="pb-2.5 pr-4 font-medium">
                    Status
                  </th>
                  <th scope="col" className="pb-2.5 pr-4 font-medium">
                    Category &amp; Sources
                  </th>
                  <th scope="col" className="pb-2.5 pr-4 font-medium">
                    Components
                  </th>
                  <th scope="col" className="pb-2.5 pr-4 font-medium">
                    Created
                  </th>
                  <th scope="col" className="pb-2.5 font-medium">
                    Updated
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {items.map((item) => (
                  <tr key={item.incident_id} className="align-top hover:bg-slate-800/30">
                    <td className="py-3 pr-4">
                      <div className="space-y-1">
                        <Link
                          to={detailPathFor(item.incident_id)}
                          state={{ fromSearch: searchQueryString }}
                          aria-label={`Inspect incident ${item.incident_id}: ${item.title}`}
                          className="font-mono text-xs font-semibold text-indigo-300 hover:text-indigo-200 hover:underline"
                        >
                          {item.incident_id}
                        </Link>
                        <p className="max-w-md font-medium text-slate-100">{item.title}</p>
                        {item.acknowledged_by && (
                          <p className="text-xs text-slate-400">
                            Ack by <span className="text-slate-300">{item.acknowledged_by}</span>
                          </p>
                        )}
                      </div>
                    </td>
                    <td className="py-3 pr-4">
                      <IncidentSeverityBadge severity={item.severity} />
                    </td>
                    <td className="py-3 pr-4">
                      <IncidentStatusBadge status={item.status} />
                    </td>
                    <td className="py-3 pr-4">
                      <div className="space-y-1.5">
                        <Badge variant="neutral">{CATEGORY_LABELS[item.category]}</Badge>
                        {item.sources.length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {item.sources.map((src) => (
                              <span
                                key={src}
                                className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-slate-300"
                              >
                                {SOURCE_LABELS[src]}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </td>
                    <td className="py-3 pr-4">
                      {item.components_affected.length > 0 ? (
                        <div className="flex max-w-44 flex-wrap gap-1">
                          {item.components_affected.map((comp) => (
                            <span
                              key={comp}
                              className="rounded border border-slate-700/80 bg-slate-950 px-1.5 py-0.5 font-mono text-xs text-slate-300"
                            >
                              {comp}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <span className="text-xs text-slate-500">—</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap py-3 pr-4 font-mono text-xs text-slate-400">
                      {formatTimestampWithDate(item.created_at)}
                    </td>
                    <td className="whitespace-nowrap py-3 font-mono text-xs text-slate-300">
                      {formatTimestampWithDate(item.updated_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Mobile card layout */}
          <div className="space-y-3 md:hidden">
            {items.map((item) => (
              <article
                key={item.incident_id}
                className="space-y-2.5 rounded-lg border border-slate-800 bg-slate-950/60 p-3.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <Link
                    to={detailPathFor(item.incident_id)}
                    state={{ fromSearch: searchQueryString }}
                    aria-label={`Inspect incident ${item.incident_id}: ${item.title}`}
                    className="font-mono text-xs font-semibold text-indigo-300 hover:text-indigo-200 hover:underline"
                  >
                    {item.incident_id}
                  </Link>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <IncidentSeverityBadge severity={item.severity} />
                    <IncidentStatusBadge status={item.status} />
                  </div>
                </div>

                <p className="text-sm font-medium text-slate-100">{item.title}</p>
                {item.acknowledged_by && (
                  <p className="text-xs text-slate-400">
                    Ack by <span className="text-slate-300">{item.acknowledged_by}</span>
                  </p>
                )}

                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <Badge variant="neutral">{CATEGORY_LABELS[item.category]}</Badge>
                  {item.sources.map((src) => (
                    <span
                      key={src}
                      className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-slate-300"
                    >
                      {SOURCE_LABELS[src]}
                    </span>
                  ))}
                </div>

                {item.components_affected.length > 0 && (
                  <p className="font-mono text-xs text-slate-300">
                    {item.components_affected.join(", ")}
                  </p>
                )}

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-2 font-mono text-[11px] text-slate-400">
                  <span>Created: {formatTimestampWithDate(item.created_at)}</span>
                  <span>Updated: {formatTimestampWithDate(item.updated_at)}</span>
                </div>
              </article>
            ))}
          </div>
        </>
      ) : null}

      {!incidents.error && incidents.data && items.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800/80 pt-3 text-xs text-slate-400">
          <span>{`Showing ${rangeStart}–${rangeEnd} of ${total}`}</span>
          <div className="flex items-center gap-2">
            <Button
              variant="secondary"
              disabled={!hasPrev || incidents.loading}
              onClick={() => onOffsetChange(Math.max(0, settledOffset - limit))}
            >
              <ChevronLeft className="h-4 w-4" aria-hidden="true" />
              <span>Previous</span>
            </Button>
            <Button
              variant="secondary"
              disabled={!hasNext || incidents.loading}
              onClick={() => onOffsetChange(settledOffset + limit)}
            >
              <span>Next</span>
              <ChevronRight className="h-4 w-4" aria-hidden="true" />
            </Button>
          </div>
        </div>
      )}
    </Card>
  );
}
