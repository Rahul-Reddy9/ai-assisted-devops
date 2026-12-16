import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { configureApiClientAuth } from "./apiClient";
import {
  getDeploymentHealth,
  getDeploymentReleases,
  getDeploymentsOverview,
  getDeploymentWorkflows,
} from "./deploymentsApi";

describe("deploymentsApi", () => {
  beforeEach(() => {
    configureApiClientAuth({
      getCsrfToken: () => "csrf-dep-123",
      onUnauthorized: vi.fn(),
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("calls all 4 deployment endpoints with expected paths and bounded query params", async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 })),
    );
    vi.stubGlobal("fetch", fetchMock);

    await getDeploymentsOverview(5);
    await getDeploymentWorkflows({ limit: 100, branch: "main", status: "completed" });
    await getDeploymentReleases(100);
    await getDeploymentHealth(true);

    const calls = fetchMock.mock.calls as [string, RequestInit][];
    expect(calls[0]![0]).toBe("/api/v1/deployments?workflow_limit=5");
    expect(calls[1]![0]).toBe(
      "/api/v1/deployments/workflows?limit=50&branch=main&status=completed",
    );
    expect(calls[2]![0]).toBe("/api/v1/deployments/releases?limit=50");
    expect(calls[3]![0]).toBe("/api/v1/deployments/health?force_refresh=true");
  });

  it("propagates 401, 403, and network errors cleanly", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: { code: "AUTHENTICATION_REQUIRED", message: "Auth required", request_id: "r1" },
          }),
          { status: 401 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: { code: "FORBIDDEN", message: "Forbidden", request_id: "r2" },
          }),
          { status: 403 },
        ),
      )
      .mockRejectedValueOnce(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);

    await expect(getDeploymentsOverview()).rejects.toMatchObject({ status: 401 });
    await expect(getDeploymentWorkflows()).rejects.toMatchObject({ status: 403 });
    await expect(getDeploymentReleases()).rejects.toMatchObject({
      status: 0,
      code: "NETWORK_ERROR",
    });
  });
});
