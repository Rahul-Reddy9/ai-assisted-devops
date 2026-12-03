import { afterEach, describe, expect, it, vi } from "vitest";
import {
  makeSyntheticHealthSnapshot,
  makeSyntheticMetricsSummary,
  makeSyntheticTimeseries,
} from "../test/observabilityFixtures";
import { configureApiClientAuth } from "./apiClient";
import {
  fetchComponentHealth,
  fetchMetricsSummary,
  fetchMetricsTimeseries,
  SUMMARY_WINDOWS,
  TIMESERIES_METRICS,
  TIMESERIES_WINDOWS,
} from "./observabilityApi";

describe("observabilityApi", () => {
  afterEach(() => {
    configureApiClientAuth({
      getCsrfToken: () => null,
      onUnauthorized: () => {},
    });
  });

  it("requests component health with credentials: include, omits CSRF header, and passes force_refresh", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(makeSyntheticHealthSnapshot()), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(makeSyntheticHealthSnapshot()), { status: 200 }),
      );
    vi.stubGlobal("fetch", fetchMock);
    configureApiClientAuth({
      getCsrfToken: () => "csrf-mem-secret",
      onUnauthorized: vi.fn(),
    });

    const first = await fetchComponentHealth();
    expect(first.overall_status).toBe("degraded");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/health/components");
    const init0 = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init0.credentials).toBe("include");
    expect((init0.headers as Headers).get("X-CSRF-Token")).toBeNull();

    await fetchComponentHealth({ forceRefresh: true });
    expect(fetchMock.mock.calls[1]?.[0]).toBe("/api/v1/health/components?force_refresh=true");
  });

  it("supports all backend-allowlisted summary and timeseries parameters", async () => {
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      const url = new URL(input, "http://localhost");
      if (url.pathname === "/api/v1/metrics/summary") {
        const win = url.searchParams.get("window") ?? "1h";
        return Promise.resolve(
          new Response(
            JSON.stringify(makeSyntheticMetricsSummary({ window: win as "1h" })),
            { status: 200 },
          ),
        );
      }
      const metric = url.searchParams.get("metric") ?? "host_cpu";
      const win = url.searchParams.get("window") ?? "1h";
      return Promise.resolve(
        new Response(
          JSON.stringify(makeSyntheticTimeseries({ metric, window: win as "1h" })),
          { status: 200 },
        ),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    for (const win of SUMMARY_WINDOWS) {
      const summary = await fetchMetricsSummary({ window: win });
      expect(summary.window).toBe(win);
    }

    for (const metricSpec of TIMESERIES_METRICS) {
      const ts = await fetchMetricsTimeseries({ metric: metricSpec.key, window: "1h" });
      expect(ts.metric).toBe(metricSpec.key);
    }

    for (const win of TIMESERIES_WINDOWS) {
      const ts = await fetchMetricsTimeseries({ metric: "host_cpu", window: win });
      expect(ts.window).toBe(win);
    }
  });

  it("rejects invalid metric and window parameters locally without issuing HTTP requests", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchMetricsSummary({ window: "99d" })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });

    await expect(
      fetchMetricsTimeseries({ metric: 'up{job="all"}', window: "1h" }),
    ).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });

    await expect(
      fetchMetricsTimeseries({ metric: "host_cpu", window: "5m" }),
    ).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects malformed JSON schemas safely with INVALID_RESPONSE", async () => {
    const brokenReadiness = makeSyntheticHealthSnapshot();
    (brokenReadiness.readiness as unknown as Record<string, unknown>).checks = null;
    const brokenSummary = makeSyntheticMetricsSummary();
    (brokenSummary.host as unknown as Record<string, unknown>).cpu_usage_percent = "bad";

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ unexpected: true }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(brokenReadiness), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(brokenSummary), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ series: "bad" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchComponentHealth()).rejects.toMatchObject({
      code: "INVALID_RESPONSE",
    });
    await expect(fetchComponentHealth()).rejects.toMatchObject({
      code: "INVALID_RESPONSE",
    });
    await expect(fetchMetricsSummary()).rejects.toMatchObject({
      code: "INVALID_RESPONSE",
    });
    await expect(fetchMetricsTimeseries({ metric: "host_cpu" })).rejects.toMatchObject({
      code: "INVALID_RESPONSE",
    });
  });

  it("distinguishes 401 vs 403/422/500/network errors and forwards AbortSignal", async () => {
    const onUnauthorized = vi.fn();
    configureApiClientAuth({
      getCsrfToken: () => null,
      onUnauthorized,
    });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "FORBIDDEN",
              message: "Insufficient permissions.",
              request_id: "req-403",
            },
          }),
          { status: 403 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "VALIDATION_ERROR",
              message: "Unsupported summary window.",
              request_id: "req-422",
            },
          }),
          { status: 422 },
        ),
      )
      .mockResolvedValueOnce(new Response("Internal error", { status: 500 }))
      .mockRejectedValueOnce(new TypeError("Socket closed"))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "INVALID_SESSION",
              message: "Invalid or expired session.",
              request_id: "req-401",
            },
          }),
          { status: 401 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchComponentHealth()).rejects.toMatchObject({ status: 403, code: "FORBIDDEN" });
    await expect(fetchMetricsSummary()).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchMetricsTimeseries({ metric: "host_cpu" })).rejects.toMatchObject({
      status: 500,
    });
    await expect(fetchComponentHealth()).rejects.toMatchObject({
      status: 0,
      code: "NETWORK_ERROR",
    });
    expect(onUnauthorized).not.toHaveBeenCalled();

    await expect(fetchComponentHealth()).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);

    const controller = new AbortController();
    const abortFetch = vi.fn().mockRejectedValue(new DOMException("Aborted", "AbortError"));
    vi.stubGlobal("fetch", abortFetch);
    await expect(fetchComponentHealth({ signal: controller.signal })).rejects.toMatchObject({
      name: "AbortError",
    });
    expect((abortFetch.mock.calls[0]?.[1] as RequestInit).signal).toBe(controller.signal);
  });
});
