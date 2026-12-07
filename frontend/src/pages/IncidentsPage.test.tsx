import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../app/AuthProvider";
import { AppRoutes } from "../routes/router";
import {
  makeSyntheticIncidentDetail,
  makeSyntheticIncidentEvidence,
  makeSyntheticIncidentList,
  makeSyntheticIncidentSummary,
} from "../test/incidentFixtures";
import type { UserRole } from "../types/api";

function mockSession(role: UserRole, permissions: string[], csrfToken = "csrf-ui-test") {
  return {
    user: {
      id: `u-${role}`,
      username: `${role}_user`,
      role,
      permissions,
      is_active: true,
    },
    csrf_token: csrfToken,
    expires_at: "2026-12-08T00:00:00+00:00",
  };
}

function renderIncidentsAt(initialPath: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("IncidentsPage and IncidentDetailPage", () => {
  it("renders list, recovers from 503 error, renders XSS-safe desktop and mobile views, and paginates", async () => {
    const user = userEvent.setup();
    let listRequests = 0;

    const list1 = makeSyntheticIncidentList({
      items: [
        makeSyntheticIncidentSummary({
          incident_id: "INC-20261207-0001",
          title: "Gateway <script>alert(1)</script> 5xx",
          severity: "CRITICAL",
          status: "DETECTED",
          category: "NETWORK",
          sources: ["LOGS"],
          components_affected: ["api-gateway"],
        }),
      ],
      total: 25,
      limit: 20,
      offset: 0,
    });
    const listPage2 = makeSyntheticIncidentList({
      items: [
        makeSyntheticIncidentSummary({
          incident_id: "INC-20261207-0021",
          title: "Worker pod OOM killed",
          severity: "HIGH",
          status: "INVESTIGATING",
          category: "CONTAINER",
          sources: ["KUBERNETES"],
          components_affected: ["worker-pod"],
        }),
      ],
      total: 25,
      limit: 20,
      offset: 20,
    });

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/incidents?")) {
        listRequests += 1;
        if (listRequests === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                error: { code: "BACKEND_BUSY", message: "Storage busy", request_id: "req-1" },
              }),
              { status: 503 },
            ),
          );
        }
        if (input.includes("offset=20")) {
          return Promise.resolve(new Response(JSON.stringify(listPage2), { status: 200 }));
        }
        return Promise.resolve(new Response(JSON.stringify(list1), { status: 200 }));
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderIncidentsAt("/incidents");

    // Initial error state + retry recovery & viewer badge on /incidents
    await waitFor(() => {
      expect(screen.getByText("Storage busy")).toBeInTheDocument();
    });
    expect(screen.getByText("Read-only access")).toBeInTheDocument();
    expect(screen.getByText(/Code: BACKEND_BUSY/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Retry" }));

    await waitFor(() => {
      expect(screen.getByText("Showing 1–1 of 25")).toBeInTheDocument();
    });
    // XSS payload is rendered safely in both desktop table and mobile cards without script tags
    expect(document.querySelectorAll("table script")).toHaveLength(0);
    expect(screen.getAllByText(/Gateway <script>alert\(1\)<\/script> 5xx/).length).toBeGreaterThanOrEqual(
      2,
    );

    // Pagination Next -> offset=20
    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => {
      expect(screen.getByText("Showing 21–21 of 25")).toBeInTheDocument();
    });
    expect(screen.getAllByText("Worker pod OOM killed").length).toBeGreaterThanOrEqual(2);
  });

  it("applies search trimming, filters, sorting, and empty-state Clear filters", async () => {
    const user = userEvent.setup();
    const oomList = makeSyntheticIncidentList({
      items: [makeSyntheticIncidentSummary({ incident_id: "INC-OOM-1", title: "Redis OOM" })],
      total: 1,
    });
    const emptyList = makeSyntheticIncidentList({ items: [], total: 0 });
    const fullList = makeSyntheticIncidentList({
      items: [makeSyntheticIncidentSummary({ incident_id: "INC-FULL-1", title: "All clear item" })],
      total: 1,
    });

    const recordedUrls: string[] = [];
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/incidents?")) {
        recordedUrls.push(input);
        if (input.includes("q=no-such-match")) {
          return Promise.resolve(new Response(JSON.stringify(emptyList), { status: 200 }));
        }
        if (input.includes("q=oom")) {
          return Promise.resolve(new Response(JSON.stringify(oomList), { status: 200 }));
        }
        return Promise.resolve(new Response(JSON.stringify(fullList), { status: 200 }));
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderIncidentsAt("/incidents?q=oom");
    await waitFor(() => {
      expect(screen.getAllByText("Redis OOM").length).toBeGreaterThanOrEqual(2);
    });
    const searchInput = screen.getByLabelText("Search ID or Title");
    expect(searchInput).toHaveValue("oom");

    // Adding leading/trailing spaces to an already-committed q value still normalizes the visible input on Apply
    fireEvent.change(searchInput, { target: { value: "  oom  " } });
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByLabelText("Search ID or Title")).toHaveValue("oom");

    // Search + filter + sort reset to empty state & empty-state Clear filters recovers
    await user.selectOptions(screen.getByLabelText("Severity"), "CRITICAL");
    await user.selectOptions(screen.getByLabelText("Sort By"), "severity");
    await user.selectOptions(screen.getByLabelText("Order"), "asc");
    fireEvent.change(searchInput, { target: { value: "  no-such-match  " } });
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(screen.getByText("No matching incidents")).toBeInTheDocument();
    });
    expect(
      recordedUrls.some(
        (u) =>
          u.includes("severity=CRITICAL") &&
          u.includes("sort_by=severity") &&
          u.includes("sort_order=asc") &&
          u.includes("q=no-such-match"),
      ),
    ).toBe(true);

    const clearButtons = screen.getAllByRole("button", { name: "Clear filters" });
    await user.click(clearButtons[1] ?? clearButtons[0]!);

    await waitFor(() => {
      expect(screen.getAllByText("All clear item").length).toBeGreaterThanOrEqual(2);
    });
    expect(screen.getByLabelText("Search ID or Title")).toHaveValue("");
  });

  it("validates inverted date ranges locally without hitting backend", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/incidents?")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticIncidentList({ items: [], total: 0 })), {
            status: 200,
          }),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderIncidentsAt("/incidents");
    await waitFor(() => {
      expect(screen.getByText("No incidents recorded")).toBeInTheDocument();
    });
    const callsBefore = fetchMock.mock.calls.length;

    await user.click(screen.getByRole("button", { name: /More filters/i }));
    await user.type(screen.getByLabelText("Updated From"), "2026-12-07T12:00");
    await user.type(screen.getByLabelText("Updated To"), "2026-12-07T08:00");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(screen.getByRole("alert")).toHaveTextContent(
      "'Updated From' must not be later than 'Updated To'.",
    );
    expect(fetchMock.mock.calls.length).toBe(callsBefore);
  });

  it("hides lifecycle write actions for viewer while rendering detail, RCA, and paginated evidence", async () => {
    const user = userEvent.setup();
    const detail = makeSyntheticIncidentDetail({ incident_id: "INC-DET-01" });
    const evPage1 = makeSyntheticIncidentEvidence({
      incident_id: "INC-DET-01",
      total: 25,
      limit: 20,
      offset: 0,
    });
    const evPage2 = makeSyntheticIncidentEvidence({
      incident_id: "INC-DET-01",
      total: 25,
      limit: 20,
      offset: 20,
      catalog_entries: [{ evidence_id: "EVID-PAGE-2", summary: "Second evidence page item" }],
      log_snippets: [],
      metric_anomalies: {},
      container_states: [],
      k8s_events: [],
      probe_failures: [],
    });

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }),
        );
      }
      if (input === "/api/v1/incidents/INC-DET-01") {
        return Promise.resolve(new Response(JSON.stringify(detail), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-DET-01/evidence?limit=20&offset=0") {
        return Promise.resolve(new Response(JSON.stringify(evPage1), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-DET-01/evidence?limit=20&offset=20") {
        return Promise.resolve(new Response(JSON.stringify(evPage2), { status: 200 }));
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderIncidentsAt("/incidents/INC-DET-01");

    await waitFor(() => {
      expect(screen.getByText("Upstream worker connection pool exhausted")).toBeInTheDocument();
    });
    expect(screen.getByText(/Read-only viewer access/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Acknowledge" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Update status" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Resolve incident" })).not.toBeInTheDocument();
    // Raw secret field name from raw alerts is never present
    expect(screen.queryByText("raw_data")).not.toBeInTheDocument();

    // Evidence pagination button loads next page independently
    expect(
      screen.getByText("Upstream connection refused on port 8080 ([REDACTED_SECRET])"),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() => {
      expect(screen.getByText("EVID-PAGE-2")).toBeInTheDocument();
    });
  });

  it("allows operator/admin to acknowledge, transition, and resolve with CSRF & version reconciliation", async () => {
    const user = userEvent.setup();
    const v1 = makeSyntheticIncidentDetail({
      incident_id: "INC-OPS-01",
      version: 1,
      status: "DETECTED",
    });
    const v2Acked = makeSyntheticIncidentDetail({
      incident_id: "INC-OPS-01",
      version: 2,
      status: "DETECTED",
      acknowledged_by: "operator_user",
      acknowledged_at: "2026-12-07T09:00:00Z",
      status_history: [
        {
          id: 1,
          from_status: "DETECTED",
          to_status: "DETECTED",
          action: "acknowledge",
          actor_username: "operator_user",
          note: "Checking logs",
          changed_at: "2026-12-07T09:00:00Z",
        },
      ],
    });
    const v3Patched = makeSyntheticIncidentDetail({
      ...v2Acked,
      version: 3,
      status: "INVESTIGATING",
    });
    const v4Resolved = makeSyntheticIncidentDetail({
      ...v3Patched,
      version: 4,
      status: "RESOLVED",
      resolved_by: "operator_user",
      resolved_at: "2026-12-07T09:10:00Z",
      resolution_notes: "Restarted gateway replicas",
    });

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              mockSession("operator", ["incidents:read", "incidents:write"], "csrf-op-123"),
            ),
            { status: 200 },
          ),
        );
      }
      if (input === "/api/v1/incidents/INC-OPS-01" && init?.method === "GET") {
        return Promise.resolve(new Response(JSON.stringify(v1), { status: 200 }));
      }
      if (input.startsWith("/api/v1/incidents/INC-OPS-01/evidence")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticIncidentEvidence({ incident_id: "INC-OPS-01" })), {
            status: 200,
          }),
        );
      }
      if (input === "/api/v1/incidents/INC-OPS-01/acknowledge" && init?.method === "POST") {
        expect((init.headers as Headers).get("X-CSRF-Token")).toBe("csrf-op-123");
        expect(JSON.parse(String(init.body))).toEqual({
          note: "Checking logs",
          expected_version: 1,
        });
        return Promise.resolve(new Response(JSON.stringify(v2Acked), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-OPS-01" && init?.method === "PATCH") {
        expect((init.headers as Headers).get("X-CSRF-Token")).toBe("csrf-op-123");
        expect(JSON.parse(String(init.body))).toEqual({
          status: "INVESTIGATING",
          expected_version: 2,
        });
        return Promise.resolve(new Response(JSON.stringify(v3Patched), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-OPS-01/resolve" && init?.method === "POST") {
        expect((init.headers as Headers).get("X-CSRF-Token")).toBe("csrf-op-123");
        expect(JSON.parse(String(init.body))).toEqual({
          resolution_summary: "Restarted gateway replicas",
          expected_version: 3,
        });
        return Promise.resolve(new Response(JSON.stringify(v4Resolved), { status: 200 }));
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderIncidentsAt("/incidents/INC-OPS-01");

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Acknowledge" })).toBeInTheDocument();
    });

    await user.type(screen.getByLabelText("Note (optional)"), "Checking logs");
    await user.click(screen.getByRole("button", { name: "Acknowledge" }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("INC-OPS-01 acknowledged");
    });

    await user.selectOptions(screen.getByLabelText("Target status"), "INVESTIGATING");
    await user.click(screen.getByRole("button", { name: "Update status" }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("transitioned to INVESTIGATING");
    });

    await user.type(
      screen.getByLabelText("Resolution summary (optional)"),
      "Restarted gateway replicas",
    );
    await user.click(screen.getByRole("button", { name: "Resolve incident" }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("INC-OPS-01 resolved");
    });
    expect(screen.getByText("Restarted gateway replicas")).toBeInTheDocument();
  });

  it("handles 404 detail missing and 401 session expiration cleanly", async () => {
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("admin", ["incidents:read", "incidents:write"])), {
            status: 200,
          }),
        );
      }
      if (input === "/api/v1/incidents/INC-NOPE") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: "INCIDENT_NOT_FOUND",
                message: "Incident not found: 'INC-NOPE'",
                request_id: "req-404",
              },
            }),
            { status: 404 },
          ),
        );
      }
      if (input.startsWith("/api/v1/incidents/INC-NOPE/evidence")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: "INCIDENT_NOT_FOUND",
                message: "Incident not found: 'INC-NOPE'",
                request_id: "req-404-ev",
              },
            }),
            { status: 404 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const notFoundView = renderIncidentsAt("/incidents/INC-NOPE");

    await waitFor(() => {
      expect(screen.getByText("Incident not found: 'INC-NOPE'")).toBeInTheDocument();
    });
    expect(screen.getByText(/Code: INCIDENT_NOT_FOUND/)).toBeInTheDocument();

    // Verify navigation back link is accessible
    const backLink = screen.getByRole("link", { name: /Back to Incidents/i });
    expect(backLink).toHaveAttribute("href", "/incidents");
    notFoundView.unmount();

    // Check 401 redirect behavior during list load
    const unauthMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/incidents")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: "INVALID_SESSION",
                message: "Session expired.",
                request_id: "req-401",
              },
            }),
            { status: 401 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", unauthMock);

    renderIncidentsAt("/incidents");
    await waitFor(() => {
      expect(within(document.body).getByRole("heading", { name: "DevOps AI Dashboard" })).toBeInTheDocument();
    });
  });

  it("handles independent evidence retry, 403 mutation error, and terminal CLOSED notice", async () => {
    const user = userEvent.setup();
    let evidenceCalls = 0;
    const activeDetail = makeSyntheticIncidentDetail({
      incident_id: "INC-EV-RETRY",
      status: "INVESTIGATING",
      version: 2,
    });
    const closedDetail = makeSyntheticIncidentDetail({
      incident_id: "INC-CLOSED-01",
      status: "CLOSED",
      version: 5,
      closed_by: "admin_user",
      closed_at: "2026-12-07T09:30:00Z",
    });

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("admin", ["incidents:read", "incidents:write"])), {
            status: 200,
          }),
        );
      }
      if (input === "/api/v1/incidents/INC-EV-RETRY") {
        return Promise.resolve(new Response(JSON.stringify(activeDetail), { status: 200 }));
      }
      if (input.startsWith("/api/v1/incidents/INC-EV-RETRY/evidence")) {
        evidenceCalls += 1;
        if (evidenceCalls === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                error: { code: "EVIDENCE_ERR", message: "Evidence read failed", request_id: "req-ev" },
              }),
              { status: 500 },
            ),
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticIncidentEvidence({ incident_id: "INC-EV-RETRY" })), {
            status: 200,
          }),
        );
      }
      if (input === "/api/v1/incidents/INC-EV-RETRY/acknowledge" && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: { code: "FORBIDDEN", message: "Missing incidents:write", request_id: "req-403" },
            }),
            { status: 403 },
          ),
        );
      }
      if (input === "/api/v1/incidents/INC-CLOSED-01") {
        return Promise.resolve(new Response(JSON.stringify(closedDetail), { status: 200 }));
      }
      if (input.startsWith("/api/v1/incidents/INC-CLOSED-01/evidence")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeSyntheticIncidentEvidence({ incident_id: "INC-CLOSED-01", has_evidence: false, total: 0, catalog_entries: [], log_snippets: [], metric_anomalies: {}, container_states: [], k8s_events: [], probe_failures: [] })),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const view = renderIncidentsAt("/incidents/INC-EV-RETRY");

    // Detail renders cleanly even when initial evidence load fails; Retry evidence load recovers
    await waitFor(() => {
      expect(screen.getByText("Evidence read failed")).toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "Retry evidence load" }));
    await waitFor(() => {
      expect(
        screen.getByText("Upstream connection refused on port 8080 ([REDACTED_SECRET])"),
      ).toBeInTheDocument();
    });

    // 403 error rendered clearly on write attempt
    await user.click(screen.getByRole("button", { name: "Acknowledge" }));
    await waitFor(() => {
      expect(screen.getByText("Missing incidents:write")).toBeInTheDocument();
    });
    view.unmount();

    // Terminal CLOSED incident hides active mutation buttons
    renderIncidentsAt("/incidents/INC-CLOSED-01");
    await waitFor(() => {
      expect(screen.getByText("Terminal CLOSED State")).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: "Resolve incident" })).not.toBeInTheDocument();
  });

  it("synchronizes draft inputs with select changes, handles Clear filters, and syncs limit=100 & advanced drawer", async () => {
    const user = userEvent.setup();
    const recordedUrls: string[] = [];

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/incidents?")) {
        recordedUrls.push(input);
        return Promise.resolve(
          new Response(
            JSON.stringify(makeSyntheticIncidentList({ items: [makeSyntheticIncidentSummary()], total: 1 })),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const view = renderIncidentsAt("/incidents");
    await waitFor(() => {
      expect(screen.getByText("Showing 1–1 of 1")).toBeInTheDocument();
    });

    // Type into Search without clicking Apply, then change Status -> includes both q and status!
    await user.type(screen.getByLabelText("Search ID or Title"), "gateway");
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeEnabled();
    await user.selectOptions(screen.getByLabelText("Status"), "INVESTIGATING");

    await waitFor(() => {
      expect(recordedUrls.some((u) => u.includes("status=INVESTIGATING") && u.includes("q=gateway"))).toBe(
        true,
      );
    });

    // Type unsaved draft and click Clear filters -> resets both URL filters and input value
    await user.type(screen.getByLabelText("Search ID or Title"), "-extra");
    await user.click(screen.getByRole("button", { name: "Clear filters" }));

    await waitFor(() => {
      expect(screen.getByLabelText("Search ID or Title")).toHaveValue("");
      expect(screen.getByLabelText("Status")).toHaveValue("");
    });
    view.unmount();

    // Navigating with limit=100 and advanced filter in URL syncs Per page select & opens More filters
    renderIncidentsAt("/incidents?limit=100&category=CONTAINER");
    await waitFor(() => {
      expect(screen.getByLabelText("Per page")).toHaveValue("100");
    });
    expect(screen.getByLabelText("Category")).toHaveValue("CONTAINER");
    // Accessibility: inputs retain focus styles without focus:outline-none suppression
    expect(screen.getByLabelText("Search ID or Title").className).not.toContain("focus:outline-none");
  });

  it("handles stale page counts during loading, out-of-range offset, related incident return search, and 409 UI reconciliation", async () => {
    const user = userEvent.setup();

    let resolvePage2!: (res: Response) => void;
    const page1 = makeSyntheticIncidentList({
      items: [makeSyntheticIncidentSummary({ incident_id: "INC-PG-1", title: "Page 1 incident" })],
      total: 25,
      limit: 20,
      offset: 0,
    });
    const outOfRange = makeSyntheticIncidentList({ items: [], total: 25, limit: 20, offset: 100 });
    const det1 = makeSyntheticIncidentDetail({
      incident_id: "INC-PG-1",
      version: 1,
      status: "DETECTED",
      related_incidents: ["INC-REL-2"],
    });
    const detRel2 = makeSyntheticIncidentDetail({
      incident_id: "INC-REL-2",
      version: 1,
      status: "DETECTED",
    });
    const detRel2Updated = makeSyntheticIncidentDetail({
      incident_id: "INC-REL-2",
      version: 2,
      status: "INVESTIGATING",
    });

    let rel2GetCount = 0;

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(
            JSON.stringify(mockSession("operator", ["incidents:read", "incidents:write"], "csrf-ui")),
            { status: 200 },
          ),
        );
      }
      if (input.includes("/api/v1/incidents?") && input.includes("offset=100")) {
        return Promise.resolve(new Response(JSON.stringify(outOfRange), { status: 200 }));
      }
      if (input.includes("/api/v1/incidents?") && input.includes("offset=20")) {
        return new Promise<Response>((resolve) => {
          resolvePage2 = resolve;
        });
      }
      if (input.startsWith("/api/v1/incidents?")) {
        return Promise.resolve(new Response(JSON.stringify(page1), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-PG-1") {
        return Promise.resolve(new Response(JSON.stringify(det1), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-REL-2" && init?.method === "GET") {
        rel2GetCount += 1;
        const payload = rel2GetCount === 1 ? detRel2 : detRel2Updated;
        return Promise.resolve(new Response(JSON.stringify(payload), { status: 200 }));
      }
      if (input.startsWith("/api/v1/incidents/INC-PG-1/evidence") || input.startsWith("/api/v1/incidents/INC-REL-2/evidence")) {
        return Promise.resolve(new Response(JSON.stringify(makeSyntheticIncidentEvidence()), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-REL-2/resolve" && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as { expected_version?: number };
        if (body.expected_version === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                error: {
                  code: "CONCURRENCY_CONFLICT",
                  message: "Expected v1, found v2",
                  request_id: "req-409",
                },
              }),
              { status: 409 },
            ),
          );
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({ ...detRel2Updated, version: 3, status: "RESOLVED", resolved_by: "operator_user" }),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    // 1. Out-of-range offset=100 distinguishes manual Refresh ("Refreshing current page…") from "Go to first page" ("Loading first page…")
    let resolveOorRefresh!: (res: Response) => void;
    let resolveRecoveryPage!: (res: Response) => void;
    const defaultImpl = fetchMock.getMockImplementation()!;
    let refreshOorPending = false;
    let recoveryPending = false;
    fetchMock.mockImplementation((input: string, init?: RequestInit) => {
      if (refreshOorPending && input.startsWith("/api/v1/incidents?") && input.includes("offset=100")) {
        refreshOorPending = false;
        return new Promise<Response>((resolve) => {
          resolveOorRefresh = resolve;
        });
      }
      if (recoveryPending && input.startsWith("/api/v1/incidents?") && !input.includes("offset=100")) {
        recoveryPending = false;
        return new Promise<Response>((resolve) => {
          resolveRecoveryPage = resolve;
        });
      }
      return defaultImpl(input, init);
    });

    const oorView = renderIncidentsAt("/incidents?offset=100&severity=HIGH");
    await waitFor(() => {
      expect(screen.getByText("Page out of range")).toBeInTheDocument();
    });
    expect(screen.queryByText(/Showing 101/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Previous" })).not.toBeInTheDocument();

    // Refreshing current out-of-range page shows "Refreshing current page…", not "Loading first page…"
    refreshOorPending = true;
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(screen.getByText("Refreshing current page…")).toBeInTheDocument();
    expect(screen.queryByText("Loading first page…")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Go to first page" })).toBeDisabled();
    await act(async () => {
      resolveOorRefresh(new Response(JSON.stringify(outOfRange), { status: 200 }));
    });
    await waitFor(() => {
      expect(screen.getByText(/Requested offset 100 exceeds/i)).toBeInTheDocument();
    });

    recoveryPending = true;
    await user.click(screen.getByRole("button", { name: "Go to first page" }));
    // While page 1 is loading from out-of-range, never flash "No matching incidents" or "No incidents recorded"
    expect(screen.getByText("Loading first page…")).toBeInTheDocument();
    expect(screen.queryByText("No matching incidents")).not.toBeInTheDocument();
    expect(screen.queryByText("No incidents recorded")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Go to first page" })).toBeDisabled();

    await act(async () => {
      resolveRecoveryPage(new Response(JSON.stringify(page1), { status: 200 }));
    });

    await waitFor(() => {
      expect(screen.getByText("Showing 1–1 of 25")).toBeInTheDocument();
    });

    // 2. While page 2 is still loading, range remains settled at 1-1 of 25 (never 21-21 of 25)
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText("Updating…")).toHaveAttribute("role", "status");
    expect(screen.getByText("Showing 1–1 of 25")).toBeInTheDocument();
    expect(screen.queryByText("Showing 21–21 of 25")).not.toBeInTheDocument();

    // Settle page 2 cleanly and click through the mobile card link -> related incident -> Back to Incidents
    await act(async () => {
      resolvePage2(
        new Response(
          JSON.stringify(
            makeSyntheticIncidentList({
              items: [makeSyntheticIncidentSummary({ incident_id: "INC-PG-1", title: "Page 2 row" })],
              total: 25,
              limit: 20,
              offset: 20,
            }),
          ),
          { status: 200 },
        ),
      );
    });
    await waitFor(() => {
      expect(screen.getByText("Showing 21–21 of 25")).toBeInTheDocument();
    });

    const mobileContainer = oorView.container.querySelector(".md\\:hidden") as HTMLElement | null;
    expect(mobileContainer).not.toBeNull();
    await user.click(
      within(mobileContainer!).getByRole("link", { name: /Inspect incident INC-PG-1/i }),
    );
    await waitFor(() => {
      expect(screen.getByRole("link", { name: "INC-REL-2" })).toBeInTheDocument();
    });
    // Heading hierarchy check: Alternative Hypothesis #1 card uses h4 inside h3 section
    const altHeading = screen.getByRole("heading", { level: 4, name: "Transient DNS lookup jitter" });
    expect(altHeading).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "INC-REL-2" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Resolve incident" })).toBeInTheDocument();
    });

    // Related incident detail preserves severity=HIGH&offset=20 in Back to Incidents link
    expect(screen.getByRole("link", { name: /Back to Incidents/i })).toHaveAttribute(
      "href",
      "/incidents?severity=HIGH&offset=20",
    );

    // 409 reconciliation in UI: click Resolve with v1 -> error + reload v2 -> retry Resolve sends v2
    await user.click(screen.getByRole("button", { name: "Resolve incident" }));
    await waitFor(() => {
      expect(screen.getByText("Expected v1, found v2")).toBeInTheDocument();
      expect(screen.getAllByText("v2").length).toBeGreaterThanOrEqual(2);
    });

    await user.click(screen.getByRole("button", { name: "Resolve incident" }));
    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("INC-REL-2 resolved");
    });
    oorView.unmount();
  });

  it("syncs advanced filter drawer across history navigation and consecutive advanced URLs without breaking manual toggle", async () => {
    const user = userEvent.setup();

    function HistoryControls() {
      const navigate = useNavigate();
      return (
        <div>
          <button
            type="button"
            onClick={() => navigate("/incidents?category=CONTAINER&component=redis&q=oom")}
          >
            Push category URL
          </button>
          <button type="button" onClick={() => navigate("/incidents?source=DOCKER")}>
            Push source URL
          </button>
          <button type="button" onClick={() => navigate(-1)}>
            History back
          </button>
          <button type="button" onClick={() => navigate(1)}>
            History forward
          </button>
        </div>
      );
    }

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/incidents?")) {
        return Promise.resolve(
          new Response(JSON.stringify(makeSyntheticIncidentList({ items: [], total: 0 })), {
            status: 200,
          }),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter initialEntries={["/incidents"]}>
        <HistoryControls />
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByLabelText("Search ID or Title")).toHaveValue("");
    });
    expect(screen.queryByLabelText("Category")).not.toBeInTheDocument();

    // Navigate to URL with advanced filters -> drawer auto-expands and populates drafts
    await user.click(screen.getByRole("button", { name: "Push category URL" }));
    await waitFor(() => {
      expect(screen.getByLabelText("Category")).toHaveValue("CONTAINER");
    });
    expect(screen.getByLabelText("Component")).toHaveValue("redis");
    expect(screen.getByLabelText("Search ID or Title")).toHaveValue("oom");

    // Navigate back -> search/component drafts reset cleanly
    await user.click(screen.getByRole("button", { name: "History back" }));
    await waitFor(() => {
      expect(screen.getByLabelText("Search ID or Title")).toHaveValue("");
    });
    expect(screen.getByLabelText("Component")).toHaveValue("");

    // Hide advanced drawer manually, go forward -> drawer re-opens cleanly
    await user.click(screen.getByRole("button", { name: /Hide filters/i }));
    expect(screen.queryByLabelText("Category")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "History forward" }));
    await waitFor(() => {
      expect(screen.getByLabelText("Category")).toHaveValue("CONTAINER");
    });

    // Manually collapsing drawer stays collapsed on non-advanced Status change, then consecutive advanced URL re-opens it
    await user.click(screen.getByRole("button", { name: /Hide filters/i }));
    expect(screen.queryByLabelText("Category")).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Status"), "DETECTED");
    expect(screen.queryByLabelText("Category")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Push source URL" }));
    await waitFor(() => {
      expect(screen.getByLabelText("Source")).toHaveValue("DOCKER");
    });
  });

  it("clears whitespace drafts, resets dateError on Back when q stays empty, and preserves typing during unrelated renders", async () => {
    const user = userEvent.setup();
    let resolveDeferredRefresh: ((res: Response) => void) | null = null;
    const baseList = makeSyntheticIncidentList({ items: [makeSyntheticIncidentSummary()], total: 1 });

    function HistoryControls() {
      const navigate = useNavigate();
      return (
        <div>
          <button type="button" onClick={() => navigate("/incidents?severity=HIGH")}>
            Push high severity URL
          </button>
          <button type="button" onClick={() => navigate(-1)}>
            History back
          </button>
        </div>
      );
    }

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }),
        );
      }
      if (input.startsWith("/api/v1/incidents?")) {
        if (resolveDeferredRefresh === null && input.includes("offset=0")) {
          // Second list load (Refresh) returns deferred promise when armed
          return Promise.resolve(new Response(JSON.stringify(baseList), { status: 200 }));
        }
        return new Promise<Response>((resolve) => {
          resolveDeferredRefresh = resolve;
        });
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter initialEntries={["/incidents"]}>
        <HistoryControls />
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByText("Showing 1–1 of 1")).toBeInTheDocument();
    });

    // Type whitespace-only spaces -> Clear filters enables and clears, or Apply normalizes input to ""
    const searchInput = screen.getByLabelText("Search ID or Title");
    fireEvent.change(searchInput, { target: { value: "   " } });
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(searchInput).toHaveValue("");

    fireEvent.change(searchInput, { target: { value: "   " } });
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(searchInput).toHaveValue("");

    // Typing while a deferred Refresh settles does NOT get overwritten by unrelated renders
    resolveDeferredRefresh = () => {};
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    await user.type(searchInput, "typing-live");
    await act(async () => {
      resolveDeferredRefresh?.(new Response(JSON.stringify(baseList), { status: 200 }));
    });
    resolveDeferredRefresh = null;
    expect(searchInput).toHaveValue("typing-live");

    // Push /incidents?severity=HIGH (q stays "" across both entries!), add unsaved draft + inverted date -> Back clears both
    await user.click(screen.getByRole("button", { name: "Push high severity URL" }));
    await waitFor(() => {
      expect(screen.getByLabelText("Severity")).toHaveValue("HIGH");
    });
    expect(searchInput).toHaveValue("");
    fireEvent.change(searchInput, { target: { value: "unsaved-q" } });
    await user.click(screen.getByRole("button", { name: /More filters/i }));
    fireEvent.change(screen.getByLabelText("Updated From"), { target: { value: "2026-12-07T14:00" } });
    fireEvent.change(screen.getByLabelText("Updated To"), { target: { value: "2026-12-07T08:00" } });

    const fetchCallsBeforeBadSelect = fetchMock.mock.calls.length;
    await user.selectOptions(screen.getByLabelText("Status"), "DETECTED");
    expect(screen.getByRole("alert")).toHaveTextContent(
      "'Updated From' must not be later than 'Updated To'.",
    );
    expect(screen.getByLabelText("Status")).toHaveValue("");
    expect(fetchMock.mock.calls.length).toBe(fetchCallsBeforeBadSelect);

    await user.click(screen.getByRole("button", { name: "History back" }));
    await waitFor(() => {
      expect(screen.getByLabelText("Severity")).toHaveValue("");
    });
    expect(searchInput).toHaveValue("");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("handles evidence out-of-range recovery, loading states, failed page switches, and pagination parity", async () => {
    const user = userEvent.setup();
    const det = makeSyntheticIncidentDetail({ incident_id: "INC-EV-OOR", status: "DETECTED", version: 1 });
    const evPage0 = makeSyntheticIncidentEvidence({
      incident_id: "INC-EV-OOR",
      total: 25,
      limit: 20,
      offset: 0,
      catalog_entries: [{ evidence_id: "EVID-P0", summary: "First page evidence" }],
    });
    const evOor = makeSyntheticIncidentEvidence({
      incident_id: "INC-EV-OOR",
      has_evidence: true,
      total: 25,
      limit: 20,
      offset: 20,
      catalog_entries: [{ evidence_id: "EVID-P1", summary: "Page 1 item" }],
    });
    const evSettledOor = makeSyntheticIncidentEvidence({
      incident_id: "INC-EV-OOR",
      has_evidence: true,
      total: 25,
      limit: 20,
      offset: 40,
      catalog_entries: [],
      log_snippets: [],
      metric_anomalies: {},
      container_states: [],
      k8s_events: [],
      probe_failures: [],
    });

    let resolveDeferredEv!: (res: Response) => void;
    let evMode: "initial" | "refresh_oor" | "recover_fail" | "recover_ok" | "next_fail" = "initial";

    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(new Response(JSON.stringify(mockSession("viewer", ["incidents:read"])), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-EV-OOR") {
        return Promise.resolve(new Response(JSON.stringify(det), { status: 200 }));
      }
      if (input.startsWith("/api/v1/incidents/INC-EV-OOR/evidence")) {
        if (evMode === "initial") {
          return Promise.resolve(new Response(JSON.stringify(evSettledOor), { status: 200 }));
        }
        if (evMode === "refresh_oor" || evMode === "recover_fail") {
          return new Promise<Response>((resolve) => {
            resolveDeferredEv = resolve;
          });
        }
        if (evMode === "recover_ok") {
          return Promise.resolve(new Response(JSON.stringify(evPage0), { status: 200 }));
        }
        if (evMode === "next_fail") {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                error: { code: "EV_ERR", message: "Evidence page switch failed", request_id: "req-ev2" },
              }),
              { status: 500 },
            ),
          );
        }
        return Promise.resolve(new Response(JSON.stringify(evOor), { status: 200 }));
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderIncidentsAt("/incidents/INC-EV-OOR");

    await waitFor(() => {
      expect(screen.getByText("Evidence page offset 40 exceeds 25 catalog entries.")).toBeInTheDocument();
    });
    // No redundant Previous page / Next page bar alongside "Go to first evidence page"
    expect(screen.queryByRole("button", { name: "Previous page" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next page" })).not.toBeInTheDocument();

    // Refreshing current out-of-range page disables button and shows Refresh wording
    evMode = "refresh_oor";
    await user.click(screen.getByRole("button", { name: "Refresh evidence" }));
    expect(screen.getByText("Refreshing current evidence page…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Go to first evidence page" })).toBeDisabled();
    await act(async () => {
      resolveDeferredEv(new Response(JSON.stringify(evSettledOor), { status: 200 }));
    });
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Go to first evidence page" })).toBeEnabled();
    });

    // Clicking Go to first evidence page shows "Loading first evidence page…" and disables button until settled
    evMode = "recover_fail";
    await user.click(screen.getByRole("button", { name: "Go to first evidence page" }));
    expect(screen.getByText("Loading first evidence page…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Go to first evidence page" })).toBeDisabled();

    // If recovery fails with 500, Previous/Next stay hidden while ErrorAlert + Retry evidence load render
    await act(async () => {
      resolveDeferredEv(
        new Response(
          JSON.stringify({ error: { code: "EV_ERR", message: "Recovery failed", request_id: "req-ev1" } }),
          { status: 500 },
        ),
      );
    });
    await waitFor(() => {
      expect(screen.getByText("Recovery failed")).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: "Previous page" })).not.toBeInTheDocument();

    // Successful subsequent recovery shows catalog & pagination bar
    evMode = "recover_ok";
    await user.click(screen.getByRole("button", { name: "Retry evidence load" }));
    await waitFor(() => {
      expect(screen.getByText("EVID-P0")).toBeInTheDocument();
      expect(screen.getByText("Showing 1–1 of 25")).toBeInTheDocument();
    });

    // Failed Next page switch hides pagination bar while error is visible
    evMode = "next_fail";
    await user.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() => {
      expect(screen.getByText("Evidence page switch failed")).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: "Previous page" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next page" })).not.toBeInTheDocument();
  });

  it("resets lifecycle drafts and targetStatus across same-status incident navigation, preserves targetStatus on version bump, keeps focus rings, and hides decorative icons", async () => {
    const user = userEvent.setup();
    const inc1 = makeSyntheticIncidentDetail({
      incident_id: "INC-LC-1",
      version: 1,
      status: "DETECTED",
      related_incidents: ["INC-LC-2", "bad..id"],
    });
    const inc2 = makeSyntheticIncidentDetail({
      incident_id: "INC-LC-2",
      version: 1,
      status: "DETECTED",
      related_incidents: [],
    });

    const inc2Acked = makeSyntheticIncidentDetail({
      incident_id: "INC-LC-2",
      version: 2,
      status: "DETECTED",
      acknowledged_by: "operator_user",
      acknowledged_at: "2026-12-07T09:05:00Z",
      related_incidents: [],
    });

    const fetchMock = vi.fn().mockImplementation((input: string, init?: RequestInit) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              mockSession("operator", ["incidents:read", "incidents:write"], "csrf-lc"),
            ),
            { status: 200 },
          ),
        );
      }
      if (input === "/api/v1/incidents/INC-LC-1" && init?.method === "GET") {
        return Promise.resolve(new Response(JSON.stringify(inc1), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-LC-2" && init?.method === "GET") {
        return Promise.resolve(new Response(JSON.stringify(inc2), { status: 200 }));
      }
      if (input === "/api/v1/incidents/INC-LC-2/acknowledge" && init?.method === "POST") {
        return Promise.resolve(new Response(JSON.stringify(inc2Acked), { status: 200 }));
      }
      if (input.includes("/evidence")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(
              makeSyntheticIncidentEvidence({
                has_evidence: false,
                total: 0,
                catalog_entries: [],
                log_snippets: [],
                metric_anomalies: {},
                container_states: [],
                k8s_events: [],
                probe_failures: [],
              }),
            ),
            { status: 200 },
          ),
        );
      }
      return Promise.resolve(new Response("Not found", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    renderIncidentsAt("/incidents/INC-LC-1");

    await waitFor(() => {
      expect(screen.getByLabelText("Target status")).toBeInTheDocument();
    });

    // Check every lifecycle control omits outline suppression classes and invalid related ID is non-link span
    const lifecycleControls = [
      screen.getByLabelText("Note (optional)"),
      screen.getByLabelText("Target status"),
      screen.getByLabelText("Transition note (optional)"),
      screen.getByLabelText("Resolution summary (optional)"),
      screen.getByRole("button", { name: "Acknowledge" }),
      screen.getByRole("button", { name: "Update status" }),
      screen.getByRole("button", { name: "Resolve incident" }),
    ];
    for (const control of lifecycleControls) {
      expect(control.className).not.toMatch(/outline-none|focus:outline-0/);
    }
    expect(screen.queryByRole("link", { name: "bad..id" })).not.toBeInTheDocument();
    expect(screen.getByText("bad..id")).toBeInTheDocument();

    // Decorative empty-state evidence icon is hidden from assistive technology
    const evEmptyHeading = screen.getByText("No correlated evidence attached");
    const evIcon = evEmptyHeading.parentElement?.parentElement?.querySelector("svg");
    expect(evIcon).toHaveAttribute("aria-hidden", "true");

    // Pick RESOLVED and type all 3 drafts, then navigate to same-status INC-LC-2 (DETECTED -> DETECTED) -> targetStatus & drafts reset!
    await user.selectOptions(screen.getByLabelText("Target status"), "RESOLVED");
    await user.type(screen.getByLabelText("Note (optional)"), "Ack draft");
    await user.type(screen.getByLabelText("Transition note (optional)"), "Transition draft");
    await user.type(screen.getByLabelText("Resolution summary (optional)"), "Resolve draft");
    await user.click(screen.getByRole("link", { name: "INC-LC-2" }));

    await waitFor(() => {
      expect(screen.getAllByText("INC-LC-2").length).toBeGreaterThan(0);
    });
    expect(screen.getByLabelText("Target status")).toHaveValue("CORRELATED");
    expect(screen.getByLabelText("Note (optional)")).toHaveValue("");
    expect(screen.getByLabelText("Transition note (optional)")).toHaveValue("");
    expect(screen.getByLabelText("Resolution summary (optional)")).toHaveValue("");

    // Select RESOLVED on INC-LC-2 and Acknowledge (v1 -> v2, same status) -> selected Target status stays RESOLVED!
    await user.selectOptions(screen.getByLabelText("Target status"), "RESOLVED");
    await user.click(screen.getByRole("button", { name: "Acknowledge" }));

    await waitFor(() => {
      expect(screen.getByRole("status")).toHaveTextContent("INC-LC-2 acknowledged");
    });
    expect(screen.getByLabelText("Target status")).toHaveValue("RESOLVED");
  });
});
