import { afterEach, describe, expect, it, vi } from "vitest";
import {
  makeSyntheticIncidentDetail,
  makeSyntheticIncidentEvidence,
  makeSyntheticIncidentList,
} from "../test/incidentFixtures";
import { configureApiClientAuth } from "./apiClient";
import {
  acknowledgeIncident,
  fetchIncidentDetail,
  fetchIncidentEvidence,
  fetchIncidents,
  isValidIncidentId,
  resolveIncident,
  updateIncidentStatus,
} from "./incidentsApi";

describe("incidentsApi", () => {
  afterEach(() => {
    configureApiClientAuth({
      getCsrfToken: () => null,
      onUnauthorized: () => {},
    });
  });

  it("fetchIncidents sends validated query params with credentials and omits CSRF on GET", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(makeSyntheticIncidentList()), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    configureApiClientAuth({
      getCsrfToken: () => "csrf-get-ignored",
      onUnauthorized: vi.fn(),
    });

    const result = await fetchIncidents({
      status: "INVESTIGATING",
      severity: "CRITICAL",
      category: "CONTAINER",
      activeOnly: true,
      source: "DOCKER",
      component: "redis",
      since: "2026-12-01T00:00:00Z",
      until: "2026-12-07T00:00:00Z",
      q: "saturation",
      sortBy: "severity",
      sortOrder: "asc",
      limit: 10,
      offset: 20,
    });

    expect(result.items).toHaveLength(2);
    const url = String(fetchMock.mock.calls[0]?.[0]);
    expect(url).toContain("/api/v1/incidents?");
    expect(url).toContain("status=INVESTIGATING");
    expect(url).toContain("severity=CRITICAL");
    expect(url).toContain("category=CONTAINER");
    expect(url).toContain("active_only=true");
    expect(url).toContain("source=DOCKER");
    expect(url).toContain("component=redis");
    expect(url).toContain("since=2026-12-01T00%3A00%3A00.000Z");
    expect(url).toContain("until=2026-12-07T00%3A00%3A00.000Z");
    expect(url).toContain("q=saturation");
    expect(url).toContain("sort_by=severity");
    expect(url).toContain("sort_order=asc");
    expect(url).toContain("limit=10");
    expect(url).toContain("offset=20");

    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.method).toBe("GET");
    expect(init.credentials).toBe("include");
    expect((init.headers as Headers).get("X-CSRF-Token")).toBeNull();
  });

  it("fetchIncidentDetail and fetchIncidentEvidence encode IDs and validate paginated payloads", async () => {
    const detailPayload = makeSyntheticIncidentDetail({ incident_id: "INC-20261207-0009" });
    const evidencePayload = makeSyntheticIncidentEvidence({
      incident_id: "INC-20261207-0009",
      limit: 1,
      offset: 1,
    });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify(detailPayload), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(evidencePayload), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    const detail = await fetchIncidentDetail(" INC-20261207-0009 ");
    expect(detail.incident_id).toBe("INC-20261207-0009");
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/incidents/INC-20261207-0009");

    const evidence = await fetchIncidentEvidence("INC-20261207-0009", { limit: 1, offset: 1 });
    expect(evidence.offset).toBe(1);
    expect(fetchMock.mock.calls[1]?.[0]).toBe(
      "/api/v1/incidents/INC-20261207-0009/evidence?limit=1&offset=1",
    );
  });

  it("acknowledgeIncident, updateIncidentStatus, and resolveIncident attach X-CSRF-Token and credentials", async () => {
    const acked = makeSyntheticIncidentDetail({
      version: 2,
      acknowledged_by: "op_user",
      acknowledged_at: "2026-12-07T08:20:00Z",
    });
    const patched = makeSyntheticIncidentDetail({ version: 3, status: "INVESTIGATING" });
    const resolved = makeSyntheticIncidentDetail({
      version: 4,
      status: "RESOLVED",
      resolved_by: "op_user",
      resolved_at: "2026-12-07T08:30:00Z",
    });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify(acked), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(patched), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(resolved), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    configureApiClientAuth({
      getCsrfToken: () => "csrf-incident-write",
      onUnauthorized: vi.fn(),
    });

    const r1 = await acknowledgeIncident("INC-20261207-0001", {
      note: "  Looking now  ",
      expected_version: 1,
    });
    expect(r1.version).toBe(2);
    const init1 = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init1.method).toBe("POST");
    expect((init1.headers as Headers).get("X-CSRF-Token")).toBe("csrf-incident-write");
    expect(init1.body).toBe(JSON.stringify({ note: "Looking now", expected_version: 1 }));

    const r2 = await updateIncidentStatus("INC-20261207-0001", {
      status: "INVESTIGATING",
      note: "   ",
      expected_version: 2,
    });
    expect(r2.status).toBe("INVESTIGATING");
    const init2 = fetchMock.mock.calls[1]?.[1] as RequestInit;
    expect(init2.method).toBe("PATCH");
    expect((init2.headers as Headers).get("X-CSRF-Token")).toBe("csrf-incident-write");
    expect(init2.body).toBe(JSON.stringify({ status: "INVESTIGATING", expected_version: 2 }));

    const r3 = await resolveIncident("INC-20261207-0001", {
      resolution_summary: "Scaled workers",
      expected_version: 3,
    });
    expect(r3.status).toBe("RESOLVED");
    const init3 = fetchMock.mock.calls[2]?.[1] as RequestInit;
    expect(init3.method).toBe("POST");
    expect((init3.headers as Headers).get("X-CSRF-Token")).toBe("csrf-incident-write");
    expect(init3.body).toBe(
      JSON.stringify({ resolution_summary: "Scaled workers", expected_version: 3 }),
    );
  });

  it("rejects malformed parameters locally with 422 VALIDATION_ERROR before fetching", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchIncidentDetail("../etc/passwd")).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidentDetail("INC..BAD")).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(
      fetchIncidents({ since: "2026-12-07T10:00:00Z", until: "2026-12-07T09:00:00Z" }),
    ).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidents({ limit: 101 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(
      updateIncidentStatus("INC-01", { status: "INVESTIGATING", expected_version: 0 }),
    ).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(acknowledgeIncident("INC-01", { expected_version: 0 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(resolveIncident("INC-01", { expected_version: 0 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidents({ q: "x".repeat(129) })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidents({ component: "c".repeat(129) })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidents({ since: "not-a-date" })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidents({ until: "invalid" })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidents({ offset: -1 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidents({ offset: 100_001 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidentEvidence("INC-01", { limit: 0 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidentEvidence("INC-01", { limit: 101 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(fetchIncidentEvidence("INC-01", { offset: 100_001 })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(acknowledgeIncident("INC-01", { note: "n".repeat(1001) })).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    await expect(
      resolveIncident("INC-01", { resolution_summary: "s".repeat(2001) }),
    ).rejects.toMatchObject({
      status: 422,
      code: "VALIDATION_ERROR",
    });
    expect(isValidIncidentId("INC-20261207-0001")).toBe(true);
    expect(isValidIncidentId("..")).toBe(false);
    expect(isValidIncidentId("INC..1")).toBe(false);
    expect(isValidIncidentId("bad/id")).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("handles NETWORK_ERROR and non-JSON 5xx error responses cleanly", async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(new Response("<html>502 Bad Gateway</html>", { status: 502 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchIncidents()).rejects.toMatchObject({
      status: 0,
      code: "NETWORK_ERROR",
    });
    await expect(fetchIncidents()).rejects.toMatchObject({
      status: 502,
      code: "HTTP_502",
    });
  });

  it("rejects malformed responses and handles 401/403/404/409 and AbortError", async () => {
    const onUnauthorized = vi.fn();
    configureApiClientAuth({ getCsrfToken: () => "csrf-1", onUnauthorized });

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ items: "bad" }), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ...makeSyntheticIncidentEvidence(),
            metric_anomalies: { cpu: "not-a-number" },
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: { code: "AUTHENTICATION_REQUIRED", message: "Expired", request_id: "r1" },
          }),
          { status: 401 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: { code: "FORBIDDEN", message: "Denied", request_id: "r2" },
          }),
          { status: 403 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: { code: "INCIDENT_NOT_FOUND", message: "Missing", request_id: "r3" },
          }),
          { status: 404 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: { code: "CONCURRENCY_CONFLICT", message: "Version mismatch", request_id: "r4" },
          }),
          { status: 409 },
        ),
      )
      .mockRejectedValueOnce(new DOMException("Aborted", "AbortError"));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchIncidents()).rejects.toMatchObject({ code: "INVALID_RESPONSE" });
    await expect(fetchIncidentEvidence("INC-01")).rejects.toMatchObject({
      code: "INVALID_RESPONSE",
    });
    await expect(fetchIncidents()).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    await expect(acknowledgeIncident("INC-01")).rejects.toMatchObject({
      status: 403,
      code: "FORBIDDEN",
    });
    await expect(fetchIncidentDetail("INC-MISSING")).rejects.toMatchObject({
      status: 404,
      code: "INCIDENT_NOT_FOUND",
    });
    await expect(resolveIncident("INC-01", { expected_version: 1 })).rejects.toMatchObject({
      status: 409,
      code: "CONCURRENCY_CONFLICT",
    });
    await expect(fetchIncidents()).rejects.toMatchObject({ name: "AbortError" });
  });
});
