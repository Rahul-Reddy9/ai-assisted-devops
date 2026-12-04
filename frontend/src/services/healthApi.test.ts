import { afterEach, describe, expect, it, vi } from "vitest";
import { configureApiClientAuth } from "./apiClient";
import { fetchHealthDetails, fetchPublicHealth } from "./healthApi";

describe("healthApi", () => {
  afterEach(() => {
    configureApiClientAuth({
      getCsrfToken: () => null,
      onUnauthorized: () => {},
    });
  });

  it("fetchPublicHealth calls /api/v1/health with credentials and skips unauthorized handler on 401", async () => {
    const onUnauthorized = vi.fn();
    configureApiClientAuth({ getCsrfToken: () => null, onUnauthorized });

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          status: "healthy",
          service: "devops-ai",
          version: "0.1.0",
          auth_required: true,
        }),
        { status: 200 },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    const res = await fetchPublicHealth();
    expect(res.status).toBe("healthy");
    expect(res.auth_required).toBe(true);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/health");
    expect((fetchMock.mock.calls[0]?.[1] as RequestInit).credentials).toBe("include");
  });

  it("fetchHealthDetails calls /api/v1/health/details and triggers onUnauthorized on 401", async () => {
    const onUnauthorized = vi.fn();
    configureApiClientAuth({ getCsrfToken: () => null, onUnauthorized });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            liveness: {
              status: "healthy",
              service: "devops-ai",
              version: "0.1.0",
              uptime_seconds: 10,
              timestamp: "2026-12-02T00:00:00+00:00",
            },
            readiness_status_code: 200,
            readiness: {
              status: "ready",
              service: "devops-ai",
              version: "0.1.0",
              checks: {},
              timestamp: "2026-12-02T00:00:00+00:00",
            },
            capabilities: {
              gemini_configured: true,
              github_configured: false,
              prometheus_configured: true,
            },
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "INVALID_SESSION",
              message: "Invalid or expired session.",
              request_id: "req-hd-401",
            },
          }),
          { status: 401 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const details = await fetchHealthDetails();
    expect(details.capabilities.gemini_configured).toBe(true);
    expect(details.capabilities.github_configured).toBe(false);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/health/details");

    await expect(fetchHealthDetails()).rejects.toMatchObject({ status: 401, code: "INVALID_SESSION" });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it("fetchHealthDetails rejects malformed response payloads with INVALID_RESPONSE", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ capabilities: {} }), { status: 200 })),
    );
    await expect(fetchHealthDetails()).rejects.toMatchObject({ code: "INVALID_RESPONSE" });
  });
});
