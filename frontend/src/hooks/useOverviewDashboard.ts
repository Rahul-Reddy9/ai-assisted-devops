import { useCallback, useEffect, useRef, useState } from "react";
import { fetchHealthDetails } from "../services/healthApi";
import { fetchComponentHealth, fetchMetricsSummary } from "../services/observabilityApi";
import type {
  ComponentHealthSnapshotResponse,
  HealthDetailsResponse,
  MetricsSummaryResponse,
  SummaryWindow,
} from "../types/api";
import { runAsyncSlice, type SliceState } from "./asyncSlice";
import { useJobsData, type JobFilterStatus } from "./useJobsData";
import { OBSERVABILITY_POLL_INTERVAL_MS } from "./useObservabilityData";

export function useOverviewDashboard(options?: {
  pollIntervalMs?: number;
  jobsLimit?: number;
}) {
  const pollIntervalMs = options?.pollIntervalMs ?? OBSERVABILITY_POLL_INTERVAL_MS;

  const [summaryWindow, setSummaryWindowState] = useState<SummaryWindow>("1h");
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [lastRefreshedAt, setLastRefreshedAt] = useState<string | null>(null);

  const [health, setHealth] = useState<SliceState<ComponentHealthSnapshotResponse>>({
    data: null,
    loading: true,
    error: null,
  });
  const [details, setDetails] = useState<SliceState<HealthDetailsResponse>>({
    data: null,
    loading: true,
    error: null,
  });
  const [summary, setSummary] = useState<SliceState<MetricsSummaryResponse>>({
    data: null,
    loading: true,
    error: null,
  });

  const jobsHook = useJobsData({ limit: options?.jobsLimit });
  const {
    loadJobs,
    loadJobDetail,
    selectedJobId,
    setStatusFilter: setJobsStatusRaw,
    setOffset: setJobsOffsetRaw,
    abortAll: abortJobs,
    resetMount: resetJobsMount,
  } = jobsHook;

  const mountedRef = useRef(true);
  const activeCycleIdRef = useRef<number | null>(null);
  const nextCycleIdRef = useRef(0);
  const summaryWindowRef = useRef<SummaryWindow>(summaryWindow);
  const selectedJobIdRef = useRef<string | null>(selectedJobId);
  useEffect(() => {
    selectedJobIdRef.current = selectedJobId;
  }, [selectedJobId]);

  const healthControllerRef = useRef<AbortController | null>(null);
  const detailsControllerRef = useRef<AbortController | null>(null);
  const summaryControllerRef = useRef<AbortController | null>(null);

  const healthSeqRef = useRef(0);
  const detailsSeqRef = useRef(0);
  const summarySeqRef = useRef(0);

  const loadHealth = useCallback(async (forceRefresh = false): Promise<boolean> => {
    return runAsyncSlice({
      mountedRef,
      controllerRef: healthControllerRef,
      seqRef: healthSeqRef,
      setState: setHealth,
      fetcher: (signal) => fetchComponentHealth({ forceRefresh, signal }),
    });
  }, []);

  const loadDetails = useCallback(async (): Promise<boolean> => {
    return runAsyncSlice({
      mountedRef,
      controllerRef: detailsControllerRef,
      seqRef: detailsSeqRef,
      setState: setDetails,
      fetcher: (signal) => fetchHealthDetails(signal),
    });
  }, []);

  const loadSummary = useCallback(async (targetWindow: SummaryWindow): Promise<boolean> => {
    return runAsyncSlice({
      mountedRef,
      controllerRef: summaryControllerRef,
      seqRef: summarySeqRef,
      setState: setSummary,
      fetcher: (signal) => fetchMetricsSummary({ window: targetWindow, signal }),
    });
  }, []);

  const runRefreshCycle = useCallback(
    async (cycleOpts?: { forceHealthRefresh?: boolean; skipIfInFlight?: boolean }) => {
      if (cycleOpts?.skipIfInFlight && activeCycleIdRef.current !== null) {
        return;
      }
      const cycleId = ++nextCycleIdRef.current;
      activeCycleIdRef.current = cycleId;
      if (!cycleOpts?.skipIfInFlight) {
        setIsRefreshing(true);
      }

      try {
        const tasks: Array<Promise<boolean>> = [
          loadHealth(cycleOpts?.forceHealthRefresh ?? false),
          loadDetails(),
          loadSummary(summaryWindowRef.current),
          loadJobs(),
        ];
        if (selectedJobIdRef.current) {
          tasks.push(loadJobDetail(selectedJobIdRef.current));
        }

        const results = await Promise.all(tasks);
        if (mountedRef.current && results.some(Boolean)) {
          setLastRefreshedAt(new Date().toISOString());
        }
      } finally {
        if (activeCycleIdRef.current === cycleId) {
          activeCycleIdRef.current = null;
          if (mountedRef.current) {
            setIsRefreshing(false);
          }
        }
      }
    },
    [loadDetails, loadHealth, loadJobDetail, loadJobs, loadSummary],
  );

  const abortLocalControllers = useCallback(() => {
    mountedRef.current = false;
    healthControllerRef.current?.abort();
    detailsControllerRef.current?.abort();
    summaryControllerRef.current?.abort();
    abortJobs();
  }, [abortJobs]);

  useEffect(() => {
    mountedRef.current = true;
    resetJobsMount();
    void runRefreshCycle({ forceHealthRefresh: false, skipIfInFlight: false });

    return () => {
      abortLocalControllers();
    };
  }, [abortLocalControllers, resetJobsMount, runRefreshCycle]);

  useEffect(() => {
    if (!autoRefresh || pollIntervalMs <= 0) {
      return;
    }
    const timer = window.setInterval(() => {
      void runRefreshCycle({ forceHealthRefresh: false, skipIfInFlight: true });
    }, pollIntervalMs);

    return () => {
      window.clearInterval(timer);
    };
  }, [autoRefresh, pollIntervalMs, runRefreshCycle]);

  const markRefreshed = useCallback(() => {
    if (mountedRef.current) {
      setLastRefreshedAt(new Date().toISOString());
    }
  }, []);

  const setSummaryWindow = useCallback(
    (nextWindow: SummaryWindow) => {
      summaryWindowRef.current = nextWindow;
      setSummaryWindowState(nextWindow);
      void loadSummary(nextWindow).then((ok) => {
        if (ok) {
          markRefreshed();
        }
      });
    },
    [loadSummary, markRefreshed],
  );

  const setJobsStatusFilter = useCallback(
    (nextStatus: JobFilterStatus) => {
      setJobsStatusRaw(nextStatus, markRefreshed);
    },
    [markRefreshed, setJobsStatusRaw],
  );

  const setJobsOffset = useCallback(
    (nextOffset: number) => {
      setJobsOffsetRaw(nextOffset, markRefreshed);
    },
    [markRefreshed, setJobsOffsetRaw],
  );

  const manualRefresh = useCallback(() => {
    return runRefreshCycle({ forceHealthRefresh: true, skipIfInFlight: false });
  }, [runRefreshCycle]);

  return {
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
    jobsState: {
      ...jobsHook,
      setStatusFilter: setJobsStatusFilter,
      setOffset: setJobsOffset,
    },
  };
}
