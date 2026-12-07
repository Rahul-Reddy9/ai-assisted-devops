import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  DEFAULT_INCIDENTS_LIMIT,
  fetchIncidents,
  isValidIncidentCategory,
  isValidIncidentSeverity,
  isValidIncidentSortField,
  isValidIncidentSource,
  isValidIncidentStatus,
  isValidSortOrder,
  MAX_INCIDENTS_LIMIT,
  MAX_PAGINATION_OFFSET,
  MAX_QUERY_STRING_LENGTH,
} from "../services/incidentsApi";
import type {
  IncidentCategory,
  IncidentListResponse,
  IncidentSeverity,
  IncidentSortField,
  IncidentSource,
  IncidentStatus,
  SortOrder,
} from "../types/api";
import { runAsyncSlice, type SliceState } from "./asyncSlice";

export interface IncidentFilterState {
  status: IncidentStatus | "";
  severity: IncidentSeverity | "";
  category: IncidentCategory | "";
  activeOnly: boolean;
  source: IncidentSource | "";
  component: string;
  since: string;
  until: string;
  q: string;
  sortBy: IncidentSortField;
  sortOrder: SortOrder;
  limit: number;
  offset: number;
}

export const DEFAULT_INCIDENT_FILTERS: IncidentFilterState = {
  status: "",
  severity: "",
  category: "",
  activeOnly: false,
  source: "",
  component: "",
  since: "",
  until: "",
  q: "",
  sortBy: "updated_at",
  sortOrder: "desc",
  limit: DEFAULT_INCIDENTS_LIMIT,
  offset: 0,
};

function parsePositiveInt(
  raw: string | null,
  fallback: number,
  min: number,
  max: number,
): number {
  if (!raw) {
    return fallback;
  }
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) {
    return fallback;
  }
  const parsed = Number(trimmed);
  if (!Number.isSafeInteger(parsed) || parsed < min || parsed > max) {
    return fallback;
  }
  return parsed;
}

export function parseIncidentSearchParams(params: URLSearchParams): IncidentFilterState {
  const statusRaw = params.get("status") ?? "";
  const severityRaw = params.get("severity") ?? "";
  const categoryRaw = params.get("category") ?? "";
  const sourceRaw = params.get("source") ?? "";
  const sortByRaw = params.get("sort_by") ?? "";
  const sortOrderRaw = params.get("sort_order") ?? "";
  const sinceRaw = params.get("since") ?? "";
  const untilRaw = params.get("until") ?? "";

  const sinceValid = sinceRaw && !Number.isNaN(Date.parse(sinceRaw)) ? sinceRaw : "";
  let untilValid = untilRaw && !Number.isNaN(Date.parse(untilRaw)) ? untilRaw : "";
  if (sinceValid && untilValid && Date.parse(sinceValid) > Date.parse(untilValid)) {
    untilValid = "";
  }

  const rawComponent = (params.get("component") ?? "").trim().slice(0, MAX_QUERY_STRING_LENGTH);
  const rawQuery = (params.get("q") ?? "").trim().slice(0, MAX_QUERY_STRING_LENGTH);

  return {
    status: isValidIncidentStatus(statusRaw) ? statusRaw : "",
    severity: isValidIncidentSeverity(severityRaw) ? severityRaw : "",
    category: isValidIncidentCategory(categoryRaw) ? categoryRaw : "",
    activeOnly: params.get("active_only") === "true",
    source: isValidIncidentSource(sourceRaw) ? sourceRaw : "",
    component: rawComponent,
    since: sinceValid,
    until: untilValid,
    q: rawQuery,
    sortBy: isValidIncidentSortField(sortByRaw) ? sortByRaw : "updated_at",
    sortOrder: isValidSortOrder(sortOrderRaw) ? sortOrderRaw : "desc",
    limit: parsePositiveInt(params.get("limit"), DEFAULT_INCIDENTS_LIMIT, 1, MAX_INCIDENTS_LIMIT),
    offset: parsePositiveInt(params.get("offset"), 0, 0, MAX_PAGINATION_OFFSET),
  };
}

export function buildIncidentSearchParams(filters: IncidentFilterState): URLSearchParams {
  const next = new URLSearchParams();
  if (filters.status) next.set("status", filters.status);
  if (filters.severity) next.set("severity", filters.severity);
  if (filters.category) next.set("category", filters.category);
  if (filters.activeOnly) next.set("active_only", "true");
  if (filters.source) next.set("source", filters.source);
  if (filters.component.trim()) next.set("component", filters.component.trim());
  if (filters.since) next.set("since", filters.since);
  if (filters.until) next.set("until", filters.until);
  if (filters.q.trim()) next.set("q", filters.q.trim());
  if (filters.sortBy !== "updated_at") next.set("sort_by", filters.sortBy);
  if (filters.sortOrder !== "desc") next.set("sort_order", filters.sortOrder);
  if (filters.limit !== DEFAULT_INCIDENTS_LIMIT) next.set("limit", String(filters.limit));
  if (filters.offset > 0) next.set("offset", String(filters.offset));
  return next;
}

export function countActiveIncidentFilters(filters: IncidentFilterState): number {
  let count = 0;
  if (filters.status) count += 1;
  if (filters.severity) count += 1;
  if (filters.category) count += 1;
  if (filters.activeOnly) count += 1;
  if (filters.source) count += 1;
  if (filters.component.trim()) count += 1;
  if (filters.since) count += 1;
  if (filters.until) count += 1;
  if (filters.q.trim()) count += 1;
  return count;
}

export function useIncidentsData() {
  const [searchParams, setSearchParams] = useSearchParams();
  const paramsKey = searchParams.toString();

  const filters = useMemo(
    () => parseIncidentSearchParams(new URLSearchParams(paramsKey)),
    [paramsKey],
  );

  const [incidents, setIncidents] = useState<SliceState<IncidentListResponse>>({
    data: null,
    loading: true,
    error: null,
  });

  const mountedRef = useRef(true);
  const controllerRef = useRef<AbortController | null>(null);
  const seqRef = useRef(0);
  const filtersRef = useRef<IncidentFilterState>(filters);
  filtersRef.current = filters;

  const loadIncidents = useCallback(
    async (target: IncidentFilterState = filtersRef.current): Promise<boolean> => {
      return runAsyncSlice({
        mountedRef,
        controllerRef,
        seqRef,
        setState: setIncidents,
        fetcher: (signal) =>
          fetchIncidents({
            status: target.status,
            severity: target.severity,
            category: target.category,
            activeOnly: target.activeOnly,
            source: target.source,
            component: target.component,
            since: target.since,
            until: target.until,
            q: target.q,
            sortBy: target.sortBy,
            sortOrder: target.sortOrder,
            limit: target.limit,
            offset: target.offset,
            signal,
          }),
      });
    },
    [],
  );

  const abortList = useCallback(() => {
    mountedRef.current = false;
    controllerRef.current?.abort();
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void loadIncidents(filters);
    return () => {
      abortList();
    };
  }, [abortList, filters, loadIncidents]);

  const updateFilters = useCallback(
    (patch: Partial<IncidentFilterState>, options?: { resetOffset?: boolean }) => {
      const resetOffset = options?.resetOffset ?? true;
      const merged: IncidentFilterState = {
        ...filtersRef.current,
        ...patch,
        offset: resetOffset ? 0 : (patch.offset ?? filtersRef.current.offset),
      };
      setSearchParams(buildIncidentSearchParams(merged));
    },
    [setSearchParams],
  );

  const setOffset = useCallback(
    (nextOffset: number) => {
      const normalized = Number.isFinite(nextOffset) ? Math.trunc(nextOffset) : 0;
      const clamped = Math.max(0, Math.min(MAX_PAGINATION_OFFSET, normalized));
      updateFilters({ offset: clamped }, { resetOffset: false });
    },
    [updateFilters],
  );

  const resetFilters = useCallback(() => {
    setSearchParams(new URLSearchParams());
  }, [setSearchParams]);

  const refresh = useCallback(() => {
    return loadIncidents(filtersRef.current);
  }, [loadIncidents]);

  return {
    filters,
    incidents,
    searchQueryString: paramsKey ? `?${paramsKey}` : "",
    updateFilters,
    setOffset,
    resetFilters,
    refresh,
  };
}
