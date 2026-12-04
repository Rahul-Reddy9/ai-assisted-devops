import { afterEach, describe, expect, it, vi } from "vitest";
import { makeSyntheticJob, makeSyntheticJobList } from "../test/overviewFixtures";
import { configureApiClientAuth } from "./apiClient";
import { cancelJob, fetchJobById, fetchJobs } from "./jobsApi";

describe("jobsApi", () => {
  afterEach(() => {
    configureApiClientAuth({
      getCsrfToken: () => null,
      onUnauthorized: () => {},
    });
  });

  it("fetchJobs sends allowlisted query params with credentials and omits CSRF on GET", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(makeSyntheticJobList()), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    configureApiClientAuth({
      getCsrfToken: () => "csrf-jobs-test",
      onUnauthorized: vi.fn(),
    });

    const list = await fetchJobs({ status: "running", limit: 15, offset: 30 });
    expect(list.items).toHaveLength(2);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/jobs?status=running&limit=15&offset=30");
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.credentials).toBe("include");
    expect((init.headers as Headers).get("X-CSRF-Token")).toBeNull();
  });

  it("fetchJobById and cancelJob encode jobId safely and attach X-CSRF-Token on POST", async () => {
    const cancelledJob = makeSyntheticJob({
      id: "job/special 1",
      status: "cancelled",
      cancel_requested: true,
    });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify(makeSyntheticJob({ id: "job/special 1" })), { status: 200 }),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify(cancelledJob), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    configureApiClientAuth({
      getCsrfToken: () => "csrf-cancel-token",
      onUnauthorized: vi.fn(),
    });

    const single = await fetchJobById("job/special 1");
    expect(single.id).toBe("job/special 1");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/jobs/job%2Fspecial%201");

    const res = await cancelJob("job/special 1");
    expect(res.status).toBe("cancelled");
    expect(fetchMock.mock.calls[1]?.[0]).toBe("/api/v1/jobs/job%2Fspecial%201/cancel");
    const cancelInit = fetchMock.mock.calls[1]?.[1] as RequestInit;
    expect(cancelInit.method).toBe("POST");
    expect(cancelInit.credentials).toBe("include");
    expect((cancelInit.headers as Headers).get("X-CSRF-Token")).toBe("csrf-cancel-token");
  });

  it("rejects invalid status, limit, offset, and empty jobId locally with 422", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJobs({ status: "bad-status" })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchJobs({ limit: 0 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchJobs({ limit: 201 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchJobs({ offset: -1 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchJobById("   ")).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(cancelJob("")).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects malformed job responses and distinguishes 401/403/404/409/AbortError", async () => {
    const onUnauthorized = vi.fn();
    configureApiClientAuth({ getCsrfToken: () => "csrf-1", onUnauthorized });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ items: "bad" }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: "missing-fields" }), { status: 200 }))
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
              code: "CONCURRENCY_CONFLICT",
              message: "Job has already reached a terminal state.",
              request_id: "req-409",
            },
          }),
          { status: 409 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "INVALID_SESSION",
              message: "Expired.",
              request_id: "req-401",
            },
          }),
          { status: 401 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchJobs()).rejects.toMatchObject({ code: "INVALID_RESPONSE" });
    await expect(fetchJobById("j-1")).rejects.toMatchObject({ code: "INVALID_RESPONSE" });
    await expect(fetchJobById("j-1")).rejects.toMatchObject({ status: 403, code: "FORBIDDEN" });
    await expect(cancelJob("j-1")).rejects.toMatchObject({
      status: 409,
      code: "CONCURRENCY_CONFLICT",
    });
    expect(onUnauthorized).not.toHaveBeenCalled();

    await expect(fetchJobs()).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);

    const controller = new AbortController();
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new DOMException("Aborted", "AbortError")));
    await expect(fetchJobs({ signal: controller.signal })).rejects.toMatchObject({
      name: "AbortError",
    });
  });
});
