import { Filter, RotateCcw, Search } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import {
  countActiveIncidentFilters,
  type IncidentFilterState,
} from "../../hooks/useIncidentsData";
import {
  INCIDENT_CATEGORIES,
  INCIDENT_SEVERITIES,
  INCIDENT_SORT_FIELDS,
  INCIDENT_SOURCES,
  INCIDENT_STATUSES,
  SORT_ORDERS,
} from "../../services/incidentsApi";
import type {
  IncidentCategory,
  IncidentSeverity,
  IncidentSortField,
  IncidentSource,
  IncidentStatus,
  SortOrder,
} from "../../types/api";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { Card } from "../ui/Card";
import {
  CATEGORY_LABELS,
  formatIncidentSeverityLabel,
  formatIncidentStatusLabel,
  SOURCE_LABELS,
} from "./incidentLabels";

interface IncidentFiltersBarProps {
  filters: IncidentFilterState;
  searchDraft: string;
  componentDraft: string;
  sinceDraft: string;
  untilDraft: string;
  dateError: string | null;
  hasDirtyDrafts: boolean;
  onSearchDraftChange: (value: string) => void;
  onComponentDraftChange: (value: string) => void;
  onSinceDraftChange: (value: string) => void;
  onUntilDraftChange: (value: string) => void;
  onApplyPatch: (patch: Partial<IncidentFilterState>) => boolean;
  onResetFilters: () => void;
}

const SORT_FIELD_LABELS: Record<IncidentSortField, string> = {
  updated_at: "Last Updated",
  created_at: "Created Time",
  severity: "Severity",
  status: "Lifecycle Status",
};

export function IncidentFiltersBar({
  filters,
  searchDraft,
  componentDraft,
  sinceDraft,
  untilDraft,
  dateError,
  hasDirtyDrafts,
  onSearchDraftChange,
  onComponentDraftChange,
  onSinceDraftChange,
  onUntilDraftChange,
  onApplyPatch,
  onResetFilters,
}: IncidentFiltersBarProps) {
  const advancedFilterKey = [
    filters.category,
    filters.source,
    filters.component,
    filters.since,
    filters.until,
  ].join("\u0000");
  const hasAdvancedFilter = Boolean(
    filters.category || filters.source || filters.component || filters.since || filters.until,
  );
  const [showAdvanced, setShowAdvanced] = useState(hasAdvancedFilter);

  useEffect(() => {
    if (hasAdvancedFilter) {
      setShowAdvanced(true);
    }
  }, [hasAdvancedFilter, advancedFilterKey]);

  const activeCount = countActiveIncidentFilters(filters);
  const canClear =
    activeCount > 0 ||
    hasDirtyDrafts ||
    filters.sortBy !== "updated_at" ||
    filters.sortOrder !== "desc";

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    onApplyPatch({});
  };

  return (
    <Card className="space-y-4 p-4 sm:p-5">
      <form onSubmit={handleSubmit} className="space-y-4" aria-label="Filter and sort incidents">
        <div className="grid gap-3 md:grid-cols-12 md:items-end">
          <div className="space-y-1.5 md:col-span-4">
            <label htmlFor="incidents-search-q" className="block text-xs font-medium text-slate-300">
              Search ID or Title
            </label>
            <div className="relative flex items-center">
              <Search
                className="pointer-events-none absolute left-2.5 h-4 w-4 text-slate-500"
                aria-hidden="true"
              />
              <input
                id="incidents-search-q"
                type="search"
                maxLength={128}
                value={searchDraft}
                onChange={(e) => onSearchDraftChange(e.target.value)}
                placeholder="e.g. INC-20261207 or 5xx spike"
                className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 pl-8 pr-3 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500"
              />
            </div>
          </div>

          <div className="space-y-1.5 md:col-span-2">
            <label htmlFor="incidents-filter-status" className="block text-xs font-medium text-slate-300">
              Status
            </label>
            <select
              id="incidents-filter-status"
              value={filters.status}
              onChange={(e) =>
                onApplyPatch({ status: e.target.value as IncidentStatus | "" })
              }
              className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500"
            >
              <option value="">All statuses</option>
              {INCIDENT_STATUSES.map((status) => (
                <option key={status} value={status}>
                  {formatIncidentStatusLabel(status)}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1.5 md:col-span-2">
            <label htmlFor="incidents-filter-severity" className="block text-xs font-medium text-slate-300">
              Severity
            </label>
            <select
              id="incidents-filter-severity"
              value={filters.severity}
              onChange={(e) =>
                onApplyPatch({ severity: e.target.value as IncidentSeverity | "" })
              }
              className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500"
            >
              <option value="">All severities</option>
              {INCIDENT_SEVERITIES.map((severity) => (
                <option key={severity} value={severity}>
                  {formatIncidentSeverityLabel(severity)}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1.5 md:col-span-2">
            <label htmlFor="incidents-sort-by" className="block text-xs font-medium text-slate-300">
              Sort By
            </label>
            <select
              id="incidents-sort-by"
              value={filters.sortBy}
              onChange={(e) =>
                onApplyPatch({ sortBy: e.target.value as IncidentSortField })
              }
              className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500"
            >
              {INCIDENT_SORT_FIELDS.map((field) => (
                <option key={field} value={field}>
                  {SORT_FIELD_LABELS[field]}
                </option>
              ))}
            </select>
          </div>

          <div className="space-y-1.5 md:col-span-2">
            <label htmlFor="incidents-sort-order" className="block text-xs font-medium text-slate-300">
              Order
            </label>
            <select
              id="incidents-sort-order"
              value={filters.sortOrder}
              onChange={(e) => onApplyPatch({ sortOrder: e.target.value as SortOrder })}
              className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500"
            >
              {SORT_ORDERS.map((order) => (
                <option key={order} value={order}>
                  {order === "desc" ? "Descending" : "Ascending"}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <label className="inline-flex min-h-9 cursor-pointer items-center gap-2 text-sm text-slate-200">
              <input
                type="checkbox"
                checked={filters.activeOnly}
                onChange={(e) => onApplyPatch({ activeOnly: e.target.checked })}
                className="h-4 w-4 rounded border-slate-600 bg-slate-950 text-indigo-500 focus:ring-indigo-500"
              />
              <span>Active only</span>
            </label>

            <Button
              variant="ghost"
              aria-expanded={showAdvanced}
              aria-controls="incidents-advanced-filters"
              onClick={() => setShowAdvanced((prev) => !prev)}
            >
              <Filter className="h-4 w-4" aria-hidden="true" />
              <span>{showAdvanced ? "Hide filters" : "More filters"}</span>
              {activeCount > 0 && <Badge variant="accent">{activeCount}</Badge>}
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button type="submit" variant="primary">
              Apply
            </Button>
            <Button variant="secondary" disabled={!canClear} onClick={onResetFilters}>
              <RotateCcw className="h-4 w-4" aria-hidden="true" />
              <span>Clear filters</span>
            </Button>
          </div>
        </div>

        {showAdvanced && (
          <div
            id="incidents-advanced-filters"
            className="grid gap-3 border-t border-slate-800/80 pt-4 sm:grid-cols-2 lg:grid-cols-5"
          >
            <div className="space-y-1.5">
              <label htmlFor="incidents-filter-category" className="block text-xs font-medium text-slate-300">
                Category
              </label>
              <select
                id="incidents-filter-category"
                value={filters.category}
                onChange={(e) =>
                  onApplyPatch({ category: e.target.value as IncidentCategory | "" })
                }
                className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500"
              >
                <option value="">All categories</option>
                {INCIDENT_CATEGORIES.map((category) => (
                  <option key={category} value={category}>
                    {CATEGORY_LABELS[category]}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="incidents-filter-source" className="block text-xs font-medium text-slate-300">
                Source
              </label>
              <select
                id="incidents-filter-source"
                value={filters.source}
                onChange={(e) =>
                  onApplyPatch({ source: e.target.value as IncidentSource | "" })
                }
                className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500"
              >
                <option value="">All sources</option>
                {INCIDENT_SOURCES.map((source) => (
                  <option key={source} value={source}>
                    {SOURCE_LABELS[source]}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="incidents-filter-component" className="block text-xs font-medium text-slate-300">
                Component
              </label>
              <input
                id="incidents-filter-component"
                type="text"
                maxLength={128}
                value={componentDraft}
                onChange={(e) => onComponentDraftChange(e.target.value)}
                placeholder="e.g. api-gateway"
                className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="incidents-filter-since" className="block text-xs font-medium text-slate-300">
                Updated From
              </label>
              <input
                id="incidents-filter-since"
                type="datetime-local"
                value={sinceDraft}
                onChange={(e) => onSinceDraftChange(e.target.value)}
                className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="incidents-filter-until" className="block text-xs font-medium text-slate-300">
                Updated To
              </label>
              <input
                id="incidents-filter-until"
                type="datetime-local"
                value={untilDraft}
                onChange={(e) => onUntilDraftChange(e.target.value)}
                className="min-h-9 w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-sm text-slate-100 focus:border-indigo-500"
              />
            </div>
          </div>
        )}

        {dateError && (
          <p role="alert" className="text-xs font-medium text-rose-300">
            {dateError}
          </p>
        )}
      </form>
    </Card>
  );
}
