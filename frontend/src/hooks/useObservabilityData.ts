import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchComponentHealth,
  fetchMetricsSummary,
  fetchMetricsTimeseries,
} from "../services/observabilityApi";
import type {
  ComponentHealthSnapshotResponse,
  MetricsSummaryResponse,
  MetricsTimeseriesResponse,
  SummaryWindow,
  TimeseriesMetricKey,
  TimeseriesWindow,
} from "../types/api";
import { formatApiErrorMessage } from "../utils/errors";

export const OBSERVABILITY_POLL_INTERVAL_MS = 30_000;

export interface FormattedSliceError {
  title: string;
  message: string;
  code: string | null;
  requestId: string | null;
}

export interface SliceState<T> {
  data: T | null;
  loading: boolean;
  error: FormattedSliceError | null;
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError";
}

export function useObservabilityData(options?: {
  includeTimeseries?: boolean;
  pollIntervalMs?: number;
}) {
  const includeTimeseries = options?.includeTimeseries ?? true;
  const pollIntervalMs = options?.pollIntervalMs ?? OBSERVABILITY_POLL_INTERVAL_MS;

  const [summaryWindow, setSummaryWindowState] = useState<SummaryWindow>("1h");
  const [timeseriesMetric, setTimeseriesMetricState] = useState<TimeseriesMetricKey>("host_cpu");
  const [timeseriesWindow, setTimeseriesWindowState] = useState<TimeseriesWindow>("1h");
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [lastRefreshedAt, setLastRefreshedAt] = useState<string | null>(null);

  const [health, setHealth] = useState<SliceState<ComponentHealthSnapshotResponse>>({
    data: null,
    loading: true,
    error: null,
  });
  const [summary, setSummary] = useState<SliceState<MetricsSummaryResponse>>({
    data: null,
    loading: true,
    error: null,
  });
  const [timeseries, setTimeseries] = useState<SliceState<MetricsTimeseriesResponse>>({
    data: null,
    loading: includeTimeseries,
    error: null,
  });

  const mountedRef = useRef(true);
  const activeCycleIdRef = useRef<number | null>(null);
  const nextCycleIdRef = useRef(0);

  const summaryWindowRef = useRef<SummaryWindow>(summaryWindow);
  const tsMetricRef = useRef<TimeseriesMetricKey>(timeseriesMetric);
  const tsWindowRef = useRef<TimeseriesWindow>(timeseriesWindow);

  const healthControllerRef = useRef<AbortController | null>(null);
  const summaryControllerRef = useRef<AbortController | null>(null);
  const timeseriesControllerRef = useRef<AbortController | null>(null);

  const healthSeqRef = useRef(0);
  const summarySeqRef = useRef(0);
  const timeseriesSeqRef = useRef(0);

  const loadHealth = useCallback(async (forceRefresh = false): Promise<boolean> => {
    healthControllerRef.current?.abort();
    const controller = new AbortController();
    healthControllerRef.current = controller;
    const seq = ++healthSeqRef.current;

    setHealth((prev) => ({ ...prev, loading: true, error: null }));
    try {
      const payload = await fetchComponentHealth({
        forceRefresh,
        signal: controller.signal,
      });
      if (!mountedRef.current || controller.signal.aborted || seq !== healthSeqRef.current) {
        return false;
      }
      setHealth({ data: payload, loading: false, error: null });
      return true;
    } catch (err) {
      if (isAbortError(err) || controller.signal.aborted) {
        return false;
      }
      if (!mountedRef.current || seq !== healthSeqRef.current) {
        return false;
      }
      setHealth((prev) => ({
        ...prev,
        loading: false,
        error: formatApiErrorMessage(err),
      }));
      return false;
    } finally {
      if (healthControllerRef.current === controller) {
        healthControllerRef.current = null;
      }
    }
  }, []);

  const loadSummary = useCallback(async (targetWindow: SummaryWindow): Promise<boolean> => {
    summaryControllerRef.current?.abort();
    const controller = new AbortController();
    summaryControllerRef.current = controller;
    const seq = ++summarySeqRef.current;

    setSummary((prev) => ({ ...prev, loading: true, error: null }));
    try {
      const payload = await fetchMetricsSummary({
        window: targetWindow,
        signal: controller.signal,
      });
      if (!mountedRef.current || controller.signal.aborted || seq !== summarySeqRef.current) {
        return false;
      }
      setSummary({ data: payload, loading: false, error: null });
      return true;
    } catch (err) {
      if (isAbortError(err) || controller.signal.aborted) {
        return false;
      }
      if (!mountedRef.current || seq !== summarySeqRef.current) {
        return false;
      }
      setSummary((prev) => ({
        ...prev,
        loading: false,
        error: formatApiErrorMessage(err),
      }));
      return false;
    } finally {
      if (summaryControllerRef.current === controller) {
        summaryControllerRef.current = null;
      }
    }
  }, []);

  const loadTimeseries = useCallback(
    async (
      targetMetric: TimeseriesMetricKey,
      targetWindow: TimeseriesWindow,
    ): Promise<boolean> => {
      if (!includeTimeseries) {
        return false;
      }
      timeseriesControllerRef.current?.abort();
      const controller = new AbortController();
      timeseriesControllerRef.current = controller;
      const seq = ++timeseriesSeqRef.current;

      setTimeseries((prev) => ({ ...prev, loading: true, error: null }));
      try {
        const payload = await fetchMetricsTimeseries({
          metric: targetMetric,
          window: targetWindow,
          signal: controller.signal,
        });
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== timeseriesSeqRef.current
        ) {
          return false;
        }
        setTimeseries({ data: payload, loading: false, error: null });
        return true;
      } catch (err) {
        if (isAbortError(err) || controller.signal.aborted) {
          return false;
        }
        if (!mountedRef.current || seq !== timeseriesSeqRef.current) {
          return false;
        }
        setTimeseries((prev) => ({
          ...prev,
          loading: false,
          error: formatApiErrorMessage(err),
        }));
        return false;
      } finally {
        if (timeseriesControllerRef.current === controller) {
          timeseriesControllerRef.current = null;
        }
      }
    },
    [includeTimeseries],
  );

  const runRefreshCycle = useCallback(
    async (optionsCycle?: { forceHealthRefresh?: boolean; skipIfInFlight?: boolean }) => {
      if (optionsCycle?.skipIfInFlight && activeCycleIdRef.current !== null) {
        return;
      }
      const cycleId = ++nextCycleIdRef.current;
      activeCycleIdRef.current = cycleId;
      if (!optionsCycle?.skipIfInFlight) {
        setIsRefreshing(true);
      }

      try {
        const tasks: Array<Promise<boolean>> = [
          loadHealth(optionsCycle?.forceHealthRefresh ?? false),
          loadSummary(summaryWindowRef.current),
        ];
        if (includeTimeseries) {
          tasks.push(loadTimeseries(tsMetricRef.current, tsWindowRef.current));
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
    [includeTimeseries, loadHealth, loadSummary, loadTimeseries],
  );

  useEffect(() => {
    mountedRef.current = true;
    void runRefreshCycle({ forceHealthRefresh: false, skipIfInFlight: false });

    return () => {
      mountedRef.current = false;
      healthControllerRef.current?.abort();
      summaryControllerRef.current?.abort();
      timeseriesControllerRef.current?.abort();
    };
  }, [runRefreshCycle]);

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

  const setSummaryWindow = useCallback(
    (nextWindow: SummaryWindow) => {
      summaryWindowRef.current = nextWindow;
      setSummaryWindowState(nextWindow);
      void loadSummary(nextWindow).then((ok) => {
        if (mountedRef.current && ok) {
          setLastRefreshedAt(new Date().toISOString());
        }
      });
    },
    [loadSummary],
  );

  const setTimeseriesMetric = useCallback(
    (nextMetric: TimeseriesMetricKey) => {
      tsMetricRef.current = nextMetric;
      setTimeseriesMetricState(nextMetric);
      void loadTimeseries(nextMetric, tsWindowRef.current).then((ok) => {
        if (mountedRef.current && ok) {
          setLastRefreshedAt(new Date().toISOString());
        }
      });
    },
    [loadTimeseries],
  );

  const setTimeseriesWindow = useCallback(
    (nextWindow: TimeseriesWindow) => {
      tsWindowRef.current = nextWindow;
      setTimeseriesWindowState(nextWindow);
      void loadTimeseries(tsMetricRef.current, nextWindow).then((ok) => {
        if (mountedRef.current && ok) {
          setLastRefreshedAt(new Date().toISOString());
        }
      });
    },
    [loadTimeseries],
  );

  const manualRefresh = useCallback(() => {
    return runRefreshCycle({ forceHealthRefresh: true, skipIfInFlight: false });
  }, [runRefreshCycle]);

  return {
    health,
    summary,
    timeseries,
    summaryWindow,
    timeseriesMetric,
    timeseriesWindow,
    setSummaryWindow,
    setTimeseriesMetric,
    setTimeseriesWindow,
    autoRefresh,
    setAutoRefresh,
    isRefreshing,
    lastRefreshedAt,
    manualRefresh,
  };
}
