import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../../app/AuthProvider";
import { AppRoutes } from "../../routes/router";
import {
  makeSyntheticHealthSnapshot,
  makeSyntheticMetricsSummary,
} from "../../test/observabilityFixtures";
import {
  makeSyntheticHealthDetails,
  makeSyntheticJob,
  makeSyntheticJobList,
} from "../../test/overviewFixtures";

function renderOverviewApp() {
  return render(
    <MemoryRouter initialEntries={["/overview"]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

function makeAuthResponse(role: "viewer" | "operator" | "admin", csrfToken = "synthetic-csrf-ov") {
  const permissions =
    role === "viewer"
      ? ["health:read", "metrics:read", "jobs:read"]
      : ["health:read", "metrics:read", "jobs:read", "jobs:cancel"];
  return {
    user: {
      id: `u-${role}`,
      username: `synthetic-${role}`,
      role,
      permissions,
      is_active: true,
    },
    csrf_token: csrfToken,
    expires_at: "2026-12-04T20:00:00+00:00",
  };
}

describe("OverviewPage (Stage 9.4.3)", () => {
  it("renders executive Control Plane summary, capabilities, 0-vs-null fidelity, and no time-series duplication", async () => {
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(makeAuthResponse("viewer")), { status: 200 }),
        );
      }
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
          new Response(
            JSON.stringify(
              makeSyntheticMetricsSummary({
                source: "local_registry",
                prometheus_available: false,
                host: { cpu_usage_percent: null, memory_used_bytes: null, memory_total_bytes: null },
                api_http: {
                  total_requests: 0,
                  error_requests_5xx: 0,
                  active_requests: 0,
                  error_rate_percent: null,
                  avg_latency_seconds: null,
                  p50_latency_seconds: null,
                  p95_latency_seconds: null,
                },
              }),
            ),
            { status: 200 },
          ),
        );
      }
      if (input.startsWith("/api/v1/jobs")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticJobList()), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${input}`));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOverviewApp();

    await waitFor(
      () => {
        expect(screen.getByText("FastAPI Backend")).toBeInTheDocument();
      },
      { timeout: 4000 },
    );

    // Overview remains concise and does not duplicate time-series charts
    expect(screen.queryByRole("heading", { name: "Time-Series Telemetry" })).not.toBeInTheDocument();

    // Uptime & Capabilities from /health/details
    expect(screen.getByText("1h 2m")).toBeInTheDocument();
    expect(screen.getByText("Prometheus: Configured")).toBeInTheDocument();
    expect(screen.getByText("Gemini: Configured")).toBeInTheDocument();
    expect(screen.getByText("GitHub: Not configured")).toBeInTheDocument();

    // 0 vs Unavailable (null) preservation + Prometheus fallback notice
    expect(
      screen.getByText((_, el) => el?.tagName === "P" && el.textContent === "0 req"),
    ).toBeInTheDocument();
    expect(screen.getByText("Prometheus fallback active")).toBeInTheDocument();
    expect(screen.getAllByText("Unavailable").length).toBeGreaterThanOrEqual(2);

    // Viewer RBAC scope: own jobs label and NO cancel buttons
    expect(screen.getByText("Own jobs")).toBeInTheDocument();
    expect(screen.getByText(/Viewer scope: displaying background jobs/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Cancel job /i })).not.toBeInTheDocument();
  });

  it("supports operator/admin job cancellation (202/200), CSRF header, safe detail rendering, and pagination", async () => {
    const user = userEvent.setup();
    const initialJobs = [
      makeSyntheticJob({
        id: "job-op-1",
        job_type: "synthetic_running_task",
        status: "running",
        progress: 55,
      }),
      makeSyntheticJob({
        id: "job-op-2",
        job_type: "synthetic_queued_task",
        status: "queued",
        progress: 0,
      }),
    ];

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(makeAuthResponse("operator", "csrf-op-token")), {
            status: 200,
          }),
        );
      }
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
      if (input === "/api/v1/jobs/job-op-1/cancel" && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticJob({
                id: "job-op-1",
                job_type: "synthetic_running_task",
                status: "running",
                cancel_requested: true,
                progress: 55,
              }),
            ),
            { status: 202 },
          ),
        );
      }
      if (input === "/api/v1/jobs/job-op-1") {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticJob({
                id: "job-op-1",
                job_type: "synthetic_running_task",
                status: "running",
                payload: { note: "<script>alert('xss')</script>" },
                error_message: "<img src=x onerror=alert(1)>",
              }),
            ),
            { status: 200 },
          ),
        );
      }
      if (input.startsWith("/api/v1/jobs")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticJobList({
                items: initialJobs,
                total: 25,
                limit: 10,
                offset: input.includes("offset=10") ? 10 : 0,
              }),
            ),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${input}`));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOverviewApp();

    await waitFor(() => {
      expect(screen.getByText("synthetic_running_task")).toBeInTheDocument();
    });
    expect(screen.getByText("All jobs")).toBeInTheDocument();

    // Cancel running job -> verifies POST + X-CSRF-Token + 202 Cancel requested badge
    await user.click(
      screen.getByRole("button", { name: "Cancel job synthetic_running_task (job-op-1)" }),
    );
    await waitFor(() => {
      expect(screen.getByText("Cancel requested")).toBeInTheDocument();
    });
    const cancelCall = fetchMock.mock.calls.find(([url]) => url === "/api/v1/jobs/job-op-1/cancel");
    expect((cancelCall?.[1] as RequestInit)?.method).toBe("POST");
    expect(((cancelCall?.[1] as RequestInit)?.headers as Headers).get("X-CSRF-Token")).toBe(
      "csrf-op-token",
    );

    // Inspect job detail -> renders XSS strings as escaped text safely
    await user.click(
      screen.getByRole("button", { name: "Inspect job synthetic_running_task (job-op-1)" }),
    );
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Job Details" })).toBeInTheDocument();
    });
    expect(screen.getByText(/<script>alert\('xss'\)<\/script>/)).toBeInTheDocument();
    expect(document.querySelector("script")).toBeNull();

    // Pagination Next -> fetches offset=10
    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/jobs?limit=10&offset=10",
        expect.anything(),
      );
    });
  });

  it("isolates individual section failures, refreshes all 4 sources manually, and handles 401 expiration", async () => {
    const user = userEvent.setup();
    let trigger401 = false;

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(makeAuthResponse("admin")), { status: 200 }),
        );
      }
      if (trigger401 && input.startsWith("/api/v1/health/components")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: "INVALID_SESSION",
                message: "Session expired.",
                request_id: "req-ov-401",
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
      // /api/v1/jobs fails with 500 initially
      return Promise.resolve(new Response("Jobs DB unavailable", { status: 500 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderOverviewApp();

    await waitFor(
      () => {
        expect(screen.getByText("FastAPI Backend")).toBeInTheDocument();
      },
      { timeout: 4000 },
    );

    // Jobs failure must NOT blank health, capabilities, or metrics summary
    expect(screen.getByRole("alert")).toHaveTextContent(/Backend service error \(HTTP 500\)/i);
    expect(screen.getByText("Prometheus: Configured")).toBeInTheDocument();
    expect(
      screen.getByText((_, el) => el?.tagName === "P" && el.textContent === "120 req"),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument();

    // Manual refresh hits all 4 endpoints (force_refresh=true on health)
    const callsBeforeRefresh = fetchMock.mock.calls.length;
    await user.click(screen.getByRole("button", { name: "Refresh overview telemetry" }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/health/components?force_refresh=true",
        expect.anything(),
      );
    });
    const newUrls = fetchMock.mock.calls.slice(callsBeforeRefresh).map(([u]) => String(u));
    expect(newUrls.some((u) => u.startsWith("/api/v1/health/details"))).toBe(true);
    expect(newUrls.some((u) => u.startsWith("/api/v1/metrics/summary"))).toBe(true);
    expect(newUrls.some((u) => u.startsWith("/api/v1/jobs"))).toBe(true);

    // Trigger 401 -> redirects to /login
    trigger401 = true;
    await user.click(screen.getByRole("button", { name: "Refresh overview telemetry" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "DevOps AI Dashboard" })).toBeInTheDocument();
    });
  });
});
