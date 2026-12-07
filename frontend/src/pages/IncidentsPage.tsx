import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { IncidentFiltersBar } from "../components/incidents/IncidentFiltersBar";
import { isoToDatetimeLocalValue } from "../components/incidents/incidentLabels";
import { IncidentTable } from "../components/incidents/IncidentTable";
import { Badge } from "../components/ui/Badge";
import { Button } from "../components/ui/Button";
import { PageHeader } from "../components/ui/PageHeader";
import { useAuth } from "../hooks/useAuth";
import {
  countActiveIncidentFilters,
  type IncidentFilterState,
  useIncidentsData,
} from "../hooks/useIncidentsData";
import { hasPermission } from "../utils/permissions";

export function IncidentsPage() {
  const { session } = useAuth();
  const user = session?.user ?? null;
  const isReadOnly = !hasPermission(user, "incidents:write");

  const {
    filters,
    incidents,
    searchQueryString,
    updateFilters,
    setOffset,
    resetFilters,
    refresh,
  } = useIncidentsData();

  const [searchDraft, setSearchDraft] = useState(filters.q);
  const [componentDraft, setComponentDraft] = useState(filters.component);
  const [sinceDraft, setSinceDraft] = useState(() => isoToDatetimeLocalValue(filters.since));
  const [untilDraft, setUntilDraft] = useState(() => isoToDatetimeLocalValue(filters.until));
  const [dateError, setDateError] = useState<string | null>(null);

  useEffect(() => {
    setSearchDraft(filters.q);
    setComponentDraft(filters.component);
    setSinceDraft(isoToDatetimeLocalValue(filters.since));
    setUntilDraft(isoToDatetimeLocalValue(filters.until));
    setDateError(null);
  }, [filters]);

  const applyDraftsAndPatch = (patch: Partial<IncidentFilterState>): boolean => {
    setDateError(null);

    let nextSince = "";
    let nextUntil = "";
    if (sinceDraft) {
      const parsed = Date.parse(sinceDraft);
      if (Number.isNaN(parsed)) {
        setDateError("Enter a valid 'Updated From' date and time.");
        return false;
      }
      nextSince = new Date(parsed).toISOString();
    }
    if (untilDraft) {
      const parsed = Date.parse(untilDraft);
      if (Number.isNaN(parsed)) {
        setDateError("Enter a valid 'Updated To' date and time.");
        return false;
      }
      nextUntil = new Date(parsed).toISOString();
    }
    if (nextSince && nextUntil && Date.parse(nextSince) > Date.parse(nextUntil)) {
      setDateError("'Updated From' must not be later than 'Updated To'.");
      return false;
    }

    const normalizedQ = searchDraft.trim();
    const normalizedComponent = componentDraft.trim();
    setSearchDraft(normalizedQ);
    setComponentDraft(normalizedComponent);
    setSinceDraft(isoToDatetimeLocalValue(nextSince));
    setUntilDraft(isoToDatetimeLocalValue(nextUntil));

    updateFilters({
      q: normalizedQ,
      component: normalizedComponent,
      since: nextSince,
      until: nextUntil,
      ...patch,
    });
    return true;
  };

  const handleResetFilters = () => {
    setSearchDraft("");
    setComponentDraft("");
    setSinceDraft("");
    setUntilDraft("");
    setDateError(null);
    resetFilters();
  };

  const activeFilterCount = countActiveIncidentFilters(filters);
  const hasDirtyDrafts = Boolean(
    searchDraft.length > 0 ||
      componentDraft.length > 0 ||
      sinceDraft ||
      untilDraft ||
      dateError !== null,
  );

  return (
    <div className="space-y-6">
      <PageHeader
        title="Incidents"
        description="Search, filter, and triage operational incidents correlated by the DevOps AI engine."
        badge={isReadOnly ? <Badge variant="neutral">Read-only access</Badge> : undefined}
        actions={
          <Button variant="secondary" disabled={incidents.loading} onClick={() => void refresh()}>
            <RefreshCw
              className={incidents.loading ? "h-4 w-4 animate-spin" : "h-4 w-4"}
              aria-hidden="true"
            />
            <span>Refresh</span>
          </Button>
        }
      />

      <IncidentFiltersBar
        filters={filters}
        searchDraft={searchDraft}
        componentDraft={componentDraft}
        sinceDraft={sinceDraft}
        untilDraft={untilDraft}
        dateError={dateError}
        hasDirtyDrafts={hasDirtyDrafts}
        onSearchDraftChange={setSearchDraft}
        onComponentDraftChange={setComponentDraft}
        onSinceDraftChange={(val) => {
          setSinceDraft(val);
          setDateError(null);
        }}
        onUntilDraftChange={(val) => {
          setUntilDraft(val);
          setDateError(null);
        }}
        onApplyPatch={applyDraftsAndPatch}
        onResetFilters={handleResetFilters}
      />

      <IncidentTable
        incidents={incidents}
        limit={filters.limit}
        offset={filters.offset}
        searchQueryString={searchQueryString}
        onLimitChange={(limit) => applyDraftsAndPatch({ limit })}
        onOffsetChange={setOffset}
        onRetry={() => void refresh()}
        onResetFilters={handleResetFilters}
        hasActiveFilters={activeFilterCount > 0}
      />
    </div>
  );
}
