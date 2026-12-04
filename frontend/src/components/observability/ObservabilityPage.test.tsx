import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../../app/AuthProvider";
import { AppRoutes } from "../../routes/router";
import {
  makeSyntheticHealthSnapshot,
  makeSyntheticMetricsSummary,
  makeSyntheticTimeseries,
} from "../../test/observabilityFixtures";

function renderObservabilityApp(initialPath = "/observability") {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

const AUTH_VIEWER_RESPONSE = {
  user: {
    id: "u-viewer",
    username: "synthetic-viewer",
    role: "viewer",
    permissions: ["health:read", "metrics:read"],
    is_active: true,
  },
  csrf_token: "synthetic-csrf-do-not-leak",
  expires_at: "2026-12-03T00:00:00+00:00",
};

describe("ObservabilityPage", () => {
  it("renders component health statuses, models, metrics summary null-vs-zero values, and time-series chart/table", async () => {
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(new Response(JSON.stringify(AUTH_VIEWER_RESPONSE), { status: 200 }));
      }
      if (input.startsWith("/api/v1/health/components")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticHealthSnapshot({
                target_duplication_warning: "Synthetic duplicate scrape warning",
                grafana_public_url: "https://grafana.synthetic.local",
              }),
            ),
            { status: 200 },
          ),
        );
      }
      if (input.startsWith("/api/v1/metrics/summary")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticMetricsSummary({
                source: "local_registry",
                prometheus_available: false,
                rate_window: null,
                unavailable_reasons: {
                  prometheus: "Prometheus is not configured; using local metrics",
                  api_quantiles: "p50/p95 quantiles require Prometheus range evaluation",
                },
                api_http: {
                  total_requests: 42,
                  error_requests_5xx: 0,
                  active_requests: 0,
                  error_rate_percent: 0,
                  avg_latency_seconds: 0.015,
                  p50_latency_seconds: null,
                  p95_latency_seconds: null,
                },
              }),
            ),
            { status: 200 },
          ),
        );
      }
      if (input.startsWith("/api/v1/metrics/timeseries")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticTimeseries()), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${input}`));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderObservabilityApp();

    await waitFor(
      () => {
        expect(screen.getByText("FastAPI Backend")).toBeInTheDocument();
      },
      { timeout: 4000 },
    );

    // Accessible status badges & model metadata
    expect(screen.getAllByText("Healthy").length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText("Degraded").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("Unavailable").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Unknown")).toBeInTheDocument();
    expect(screen.getByText("Not configured")).toBeInTheDocument();
    expect(screen.getByText("Model: synthetic-llama-test")).toBeInTheDocument();
    expect(screen.getByText("Synthetic duplicate scrape warning")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Grafana" })).toHaveAttribute(
      "href",
      "https://grafana.synthetic.local/",
    );

    // Null vs zero accuracy
    expect(screen.getByText("42")).toBeInTheDocument();
    expect(screen.getByText("0.00%")).toBeInTheDocument();
    expect(screen.getByText("15.0 ms")).toBeInTheDocument();
    expect(screen.getByText(/Prometheus unavailable — showing Local Registry telemetry/i)).toBeInTheDocument();

    // Time-series SVG chart + accessible data table preserving null vs 0
    expect(
      screen.getByRole("img", { name: /Host CPU Usage time-series chart over 1h in percent/i }),
    ).toBeInTheDocument();
    expect(screen.getByText("14.50%")).toBeInTheDocument();
    expect(screen.getByText("10.00%")).toBeInTheDocument();

    // Never expose CSRF secrets in rendered text
    expect(screen.queryByText("synthetic-csrf-do-not-leak")).not.toBeInTheDocument();
  });

  it("blocks unsafe non-http Grafana links", async () => {
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(new Response(JSON.stringify(AUTH_VIEWER_RESPONSE), { status: 200 }));
      }
      if (input.startsWith("/api/v1/health/components")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticHealthSnapshot({
                grafana_public_url: "javascript:alert(1)",
              }),
            ),
            { status: 200 },
          ),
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

    renderObservabilityApp();

    await waitFor(
      () => {
        expect(screen.getByText("FastAPI Backend")).toBeInTheDocument();
      },
      { timeout: 4000 },
    );
    expect(screen.queryByRole("link", { name: "Open Grafana" })).not.toBeInTheDocument();
  });

  it("handles empty metrics, unavailable timeseries, and partial endpoint failures without auth redirect", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(new Response(JSON.stringify(AUTH_VIEWER_RESPONSE), { status: 200 }));
      }
      if (input.startsWith("/api/v1/health/components")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticHealthSnapshot()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/metrics/summary")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticMetricsSummary({
                prometheus_available: false,
                source: "local_registry",
                host: { cpu_usage_percent: null, memory_used_bytes: null, memory_total_bytes: null },
                api_http: {
                  total_requests: null,
                  error_requests_5xx: null,
                  active_requests: null,
                  error_rate_percent: null,
                  avg_latency_seconds: null,
                  p50_latency_seconds: null,
                  p95_latency_seconds: null,
                },
                engine: {
                  generation_requests_total: null,
                  generation_failures_total: null,
                  validation_warnings_total: null,
                  validation_errors_total: null,
                  log_anomalies_total: null,
                  active_incidents_total: null,
                  finops_operations_total: null,
                },
              }),
            ),
            { status: 200 },
          ),
        );
      }
      if (input.includes("metric=api_latency_p95")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticTimeseries({
                metric: "api_latency_p95",
                available: false,
                source: "unavailable",
                unavailable_reason: "Prometheus is not configured",
                series: [],
              }),
            ),
            { status: 200 },
          ),
        );
      }
      // Initial timeseries fails with HTTP 500
      return Promise.resolve(new Response("Prometheus proxy failure", { status: 500 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderObservabilityApp();

    await waitFor(
      () => {
        expect(screen.getByText("FastAPI Backend")).toBeInTheDocument();
      },
      { timeout: 4000 },
    );

    // Empty summary metrics notice
    expect(screen.getByText("Metrics have not been populated yet")).toBeInTheDocument();

    // Timeseries failed with 500 -> alert shown, user NOT redirected to login, health/summary remain rendered
    expect(screen.getByRole("alert")).toHaveTextContent(/Backend service error \(HTTP 500\)/i);
    expect(screen.getByRole("heading", { name: "Observability" })).toBeInTheDocument();

    // Change metric to one returning available: false -> clean unavailable empty state
    await user.selectOptions(screen.getByLabelText("Metric"), "api_latency_p95");
    await waitFor(() => {
      expect(screen.getByText("Time-series data is currently unavailable")).toBeInTheDocument();
    });
    expect(screen.getByText("Prometheus is not configured")).toBeInTheDocument();
  });

  it("supports manual refresh (force_refresh=true), window switches, and redirects on 401", async () => {
    const user = userEvent.setup();
    let expireSession = false;

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(new Response(JSON.stringify(AUTH_VIEWER_RESPONSE), { status: 200 }));
      }
      if (expireSession && input.startsWith("/api/v1/health/components")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: "INVALID_SESSION",
                message: "Invalid or expired session.",
                request_id: "req-exp-401",
              },
            }),
            { status: 401 },
          ),
        );
      }
      if (input.startsWith("/api/v1/health/components")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticHealthSnapshot()), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/metrics/summary")) {
        const win = new URL(input, "http://localhost").searchParams.get("window") ?? "1h";
        return Promise.resolve(
          new Response(
            JSON.stringify(makeSyntheticMetricsSummary({ window: win as "1h" })),
            { status: 200 },
          ),
        );
      }
      const url = new URL(input, "http://localhost");
      return Promise.resolve(
        new Response(
          JSON.stringify(
            makeSyntheticTimeseries({
              metric: url.searchParams.get("metric") ?? "host_cpu",
              window: (url.searchParams.get("window") ?? "1h") as "1h",
            }),
          ),
          { status: 200 },
        ),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    renderObservabilityApp();

    await waitFor(() => {
      expect(screen.getByText(/Last updated /i)).toBeInTheDocument();
    });

    await user.selectOptions(screen.getByLabelText("Summary window"), "5m");
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/metrics/summary?window=5m",
        expect.anything(),
      );
    });

    await user.selectOptions(screen.getByLabelText("Time window"), "24h");
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/metrics/timeseries?metric=host_cpu&window=24h",
        expect.anything(),
      );
    });

    await user.click(screen.getByRole("button", { name: "Refresh observability telemetry" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/health/components?force_refresh=true",
        expect.anything(),
      );
    });

    // Simulate expired session triggering 401 on subsequent refresh -> redirects to /login
    expireSession = true;
    await user.click(screen.getByRole("button", { name: "Refresh observability telemetry" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "DevOps AI Dashboard" })).toBeInTheDocument();
    });
  });

  it("displays 403 error alert cleanly without redirecting when role lacks permission", async () => {
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(new Response(JSON.stringify(AUTH_VIEWER_RESPONSE), { status: 200 }));
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            error: {
              code: "FORBIDDEN",
              message: "Insufficient permissions for this operation.",
              request_id: "req-forbidden-1",
            },
          }),
          { status: 403 },
        ),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    renderObservabilityApp();

    await waitFor(() => {
      expect(screen.getAllByRole("alert").length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.getAllByRole("alert")[0]).toHaveTextContent("Access denied");
    expect(screen.getByRole("heading", { name: "Observability" })).toBeInTheDocument();
  });
});
