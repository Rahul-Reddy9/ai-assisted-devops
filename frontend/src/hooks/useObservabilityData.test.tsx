import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  makeSyntheticHealthSnapshot,
  makeSyntheticMetricsSummary,
  makeSyntheticTimeseries,
} from "../test/observabilityFixtures";
import { useObservabilityData } from "./useObservabilityData";

describe("useObservabilityData", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("polls every 30s without overlap, aborts on unmount, and clears interval cleanly", async () => {
    vi.useFakeTimers();

    let healthCalls = 0;
    const signals: AbortSignal[] = [];

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (init?.signal) {
        signals.push(init.signal);
      }
      if (input.startsWith("/api/v1/health/components")) {
        healthCalls += 1;
        // Keep the 2nd poll pending forever until aborted to test overlap suppression + unmount abort
        if (healthCalls === 2) {
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("Aborted", "AbortError"));
            });
          });
        }
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticHealthSnapshot()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/metrics/summary")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticMetricsSummary()), { status: 200 }),
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify(makeSyntheticTimeseries()), { status: 200 }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result, unmount } = renderHook(() =>
      useObservabilityData({ includeTimeseries: true, pollIntervalMs: 30_000 }),
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current.health.loading).toBe(false);
    expect(healthCalls).toBe(1);

    // Trigger 30s automatic poll (2nd health call hangs intentionally)
    await act(async () => {
      vi.advanceTimersByTime(30_000);
      await Promise.resolve();
    });
    expect(healthCalls).toBe(2);

    // Advance another 30s while 2nd poll is still in flight -> must NOT overlap
    await act(async () => {
      vi.advanceTimersByTime(30_000);
      await Promise.resolve();
    });
    expect(healthCalls).toBe(2);

    unmount();
    expect(signals.some((s) => s.aborted)).toBe(true);

    // Advancing timers after unmount must not issue any more requests
    const countAfterUnmount = fetchMock.mock.calls.length;
    await act(async () => {
      vi.advanceTimersByTime(60_000);
      await Promise.resolve();
    });
    expect(fetchMock.mock.calls.length).toBe(countAfterUnmount);
  });

  it("prevents stale slower timeseries responses from overwriting newer selections", async () => {
    let resolveSlowCpu!: (resp: Response) => void;
    const slowCpuPromise = new Promise<Response>((resolve) => {
      resolveSlowCpu = resolve;
    });

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input.startsWith("/api/v1/health/components")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticHealthSnapshot()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/metrics/summary")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticMetricsSummary()), { status: 200 }),
        );
      }
      const url = new URL(input, "http://localhost");
      const metric = url.searchParams.get("metric");
      if (metric === "host_cpu") {
        return slowCpuPromise;
      }
      return Promise.resolve(
        new Response(
          JSON.stringify(
            makeSyntheticTimeseries({
              metric: "api_latency_p95",
              metric_name: "devops_ai_api_http_request_duration_seconds",
              unit: "seconds",
              series: [
                {
                  label: "synthetic_p95",
                  points: [{ timestamp: "2026-12-02T12:00:00+00:00", value: 0.042 }],
                },
              ],
            }),
          ),
          { status: 200 },
        ),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useObservabilityData({ includeTimeseries: true }));

    await waitFor(() => {
      expect(result.current.health.loading).toBe(false);
    });

    // Switch quickly from slow host_cpu to fast api_latency_p95
    act(() => {
      result.current.setTimeseriesMetric("api_latency_p95");
    });

    await waitFor(() => {
      expect(result.current.timeseries.data?.metric).toBe("api_latency_p95");
    });

    // Now resolve the stale host_cpu promise late
    await act(async () => {
      resolveSlowCpu(
        new Response(
          JSON.stringify(makeSyntheticTimeseries({ metric: "host_cpu" })),
          { status: 200 },
        ),
      );
      await Promise.resolve();
    });

    expect(result.current.timeseries.data?.metric).toBe("api_latency_p95");
  });
});
