import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClientError } from "../utils/errors";
import { apiRequest, configureApiClientAuth } from "./apiClient";

describe("apiClient", () => {
  afterEach(() => {
    configureApiClientAuth({
      getCsrfToken: () => null,
      onUnauthorized: () => {},
    });
  });

  it("includes credentials on GET requests and omits X-CSRF-Token", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "healthy" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    configureApiClientAuth({
      getCsrfToken: () => "csrf-mem-123",
      onUnauthorized: vi.fn(),
    });

    const data = await apiRequest<{ status: string }>("/health");
    expect(data.status).toBe("healthy");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/v1/health");
    expect(init.credentials).toBe("include");
    const headers = init.headers as Headers;
    expect(headers.get("X-CSRF-Token")).toBeNull();
  });

  it("attaches X-CSRF-Token on unsafe requests unless skipped for login", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "ok" }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "ok" }), { status: 200 }),
      );
    vi.stubGlobal("fetch", fetchMock);
    configureApiClientAuth({
      getCsrfToken: () => "csrf-token-xyz",
      onUnauthorized: vi.fn(),
    });

    await apiRequest("/auth/logout", { method: "POST" });
    const logoutInit = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect((logoutInit.headers as Headers).get("X-CSRF-Token")).toBe("csrf-token-xyz");

    await apiRequest("/auth/login", {
      method: "POST",
      body: { username: "admin", password: "test-password-input" },
      skipCsrfHeader: true,
    });
    const loginInit = fetchMock.mock.calls[1]?.[1] as RequestInit;
    expect((loginInit.headers as Headers).get("X-CSRF-Token")).toBeNull();
  });

  it("parses standardized backend ErrorResponse and fires onUnauthorized on 401", async () => {
    const onUnauthorized = vi.fn();
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          error: {
            code: "INVALID_SESSION",
            message: "Invalid or expired session.",
            request_id: "req-401-abc",
          },
        }),
        { status: 401, headers: { "Retry-After": "15" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    configureApiClientAuth({
      getCsrfToken: () => null,
      onUnauthorized,
    });

    await expect(apiRequest("/health/components")).rejects.toMatchObject({
      name: "ApiClientError",
      status: 401,
      code: "INVALID_SESSION",
      message: "Invalid or expired session.",
      requestId: "req-401-abc",
      retryAfterSeconds: 15,
    } satisfies Partial<ApiClientError>);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });
});
