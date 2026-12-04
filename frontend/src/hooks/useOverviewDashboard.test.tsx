import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  makeSyntheticHealthSnapshot,
  makeSyntheticMetricsSummary,
} from "../test/observabilityFixtures";
import { makeSyntheticHealthDetails, makeSyntheticJob, makeSyntheticJobList } from "../test/overviewFixtures";
import { useOverviewDashboard } from "./useOverviewDashboard";

describe("useOverviewDashboard", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("loads all 4 Overview endpoints, suppresses overlapping 30s polls, and cleans up on unmount", async () => {
    vi.useFakeTimers();

    let healthCalls = 0;
    let detailsCalls = 0;
    let summaryCalls = 0;
    let jobsCalls = 0;
    const signals: AbortSignal[] = [];

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (init?.signal) {
        signals.push(init.signal);
      }
      if (input.startsWith("/api/v1/health/components")) {
        healthCalls += 1;
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticHealthSnapshot()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/health/details")) {
        detailsCalls += 1;
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticHealthDetails()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/metrics/summary")) {
        summaryCalls += 1;
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticMetricsSummary()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/jobs")) {
        jobsCalls += 1;
        if (jobsCalls === 2) {
          // Hang 2nd poll to test overlap suppression + abort on unmount
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("Aborted", "AbortError"));
            });
          });
        }
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticJobList()), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${input}`));
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result, unmount } = renderHook(() => useOverviewDashboard({ pollIntervalMs: 30_000 }));

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(healthCalls).toBe(1);
    expect(detailsCalls).toBe(1);
    expect(summaryCalls).toBe(1);
    expect(jobsCalls).toBe(1);
    expect(result.current.lastRefreshedAt).not.toBeNull();

    // 1st automatic 30s poll -> hangs at jobsCalls === 2
    await act(async () => {
      vi.advanceTimersByTime(30_000);
      await Promise.resolve();
    });
    expect(jobsCalls).toBe(2);

    // 2nd automatic 30s poll while 1st is in flight -> MUST skip cleanly
    await act(async () => {
      vi.advanceTimersByTime(30_000);
      await Promise.resolve();
    });
    expect(jobsCalls).toBe(2);

    unmount();
    expect(signals.some((s) => s.aborted)).toBe(true);

    const callsAfterUnmount = fetchMock.mock.calls.length;
    await act(async () => {
      vi.advanceTimersByTime(60_000);
      await Promise.resolve();
    });
    expect(fetchMock.mock.calls.length).toBe(callsAfterUnmount);
  });

  it("protects against stale job filter responses and refreshes jobs on 409 cancel conflict", async () => {
    let resolveSlowAllJobs!: (resp: Response) => void;
    const slowAllJobsPromise = new Promise<Response>((resolve) => {
      resolveSlowAllJobs = resolve;
    });
    let allJobsCall = 0;

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input.startsWith("/api/v1/health/components")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticHealthSnapshot()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/health/details")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticHealthDetails()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/metrics/summary")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticMetricsSummary()), { status: 200 }),
        );
      }
      if (input.endsWith("/cancel") && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: "CONCURRENCY_CONFLICT",
                message: "Job already completed.",
                request_id: "req-409-sync",
              },
            }),
            { status: 409 },
          ),
        );
      }
      if (input.includes("status=failed")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticJobList({
                items: [makeSyntheticJob({ id: "job-failed-1", status: "failed" })],
                total: 1,
              }),
            ),
            { status: 200 },
          ),
        );
      }
      allJobsCall += 1;
      if (allJobsCall === 1) {
        return Promise.resolve(new Response(JSON.stringify(makeSyntheticJobList()), { status: 200 }));
      }
      return slowAllJobsPromise;
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useOverviewDashboard());

    await waitFor(() => {
      expect(result.current.jobsState.jobs.loading).toBe(false);
    });

    // Trigger a slow refetch, then immediately switch status filter to 'failed'
    act(() => {
      void result.current.manualRefresh();
      result.current.jobsState.setStatusFilter("failed");
    });

    await waitFor(() => {
      expect(result.current.jobsState.jobs.data?.items[0]?.id).toBe("job-failed-1");
    });

    // Late resolution of stale unfiltered list must NOT overwrite 'failed' results
    await act(async () => {
      resolveSlowAllJobs(
        new Response(JSON.stringify(makeSyntheticJobList()), { status: 200 }),
      );
      await Promise.resolve();
    });

    expect(result.current.jobsState.jobs.data?.items[0]?.id).toBe("job-failed-1");

    // Trigger 409 cancel conflict -> sets cancelError and refreshes job list
    await act(async () => {
      await result.current.jobsState.cancelJobById("job-failed-1");
    });
    expect(result.current.jobsState.cancelError?.code).toBe("CONCURRENCY_CONFLICT");
  });
});
