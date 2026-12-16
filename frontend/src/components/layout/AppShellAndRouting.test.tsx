import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../../app/AuthProvider";
import { NAV_ROUTES } from "../../routes/navigation";
import { AppRoutes } from "../../routes/router";
import {
  makeSyntheticHealthSnapshot,
  makeSyntheticMetricsSummary,
  makeSyntheticTimeseries,
} from "../../test/observabilityFixtures";
import { makeSyntheticIncidentList } from "../../test/incidentFixtures";
import { makeSyntheticHealthDetails, makeSyntheticJobList } from "../../test/overviewFixtures";

function renderAppAt(initialPath: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

function mockAuthenticatedApi(userPayload: {
  id: string;
  username: string;
  role: "admin" | "operator" | "viewer";
  permissions: string[];
  is_active: boolean;
}, csrfToken = "csrf-shell-test") {
  return vi.fn().mockImplementation((input: string) => {
    if (input === "/api/v1/auth/me") {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            user: userPayload,
            csrf_token: csrfToken,
            expires_at: "2026-12-03T00:00:00+00:00",
          }),
          { status: 200 },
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
    if (input.startsWith("/api/v1/metrics/timeseries")) {
      return Promise.resolve(
        new Response(JSON.stringify(makeSyntheticTimeseries()), { status: 200 }),
      );
    }
    if (input.startsWith("/api/v1/jobs")) {
      return Promise.resolve(
        new Response(JSON.stringify(makeSyntheticJobList()), { status: 200 }),
      );
    }
    if (input.startsWith("/api/v1/incidents")) {
      return Promise.resolve(
        new Response(JSON.stringify(makeSyntheticIncidentList()), { status: 200 }),
      );
    }
    return Promise.resolve(new Response("Not found", { status: 404 }));
  });
}

describe("AppShell and protected routing", () => {
  it("redirects unauthenticated users from protected routes to /login", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            error: {
              code: "AUTHENTICATION_REQUIRED",
              message: "Authentication required.",
              request_id: "req-auth-1",
            },
          }),
          { status: 401 },
        ),
      ),
    );

    renderAppAt("/observability");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "DevOps AI Dashboard" })).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("renders all 7 nav routes, live overview telemetry, sidebar toggle, and placeholder notices", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      mockAuthenticatedApi(
        {
          id: "u-viewer",
          username: "viewonly",
          role: "viewer",
          permissions: ["health:read", "metrics:read"],
          is_active: true,
        },
        "csrf-shell-test",
      ),
    );

    renderAppAt("/overview");

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument();
    });

    const primaryNav = screen.getByRole("navigation", { name: "Primary navigation" });
    for (const item of NAV_ROUTES) {
      expect(within(primaryNav).getByRole("link", { name: item.label })).toBeInTheDocument();
    }
    expect(screen.getByText("viewonly")).toBeInTheDocument();
    expect(screen.getByText("Viewer")).toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText("FastAPI Backend")).toBeInTheDocument();
    });

    const collapseBtn = screen.getByRole("button", { name: "Collapse sidebar" });
    expect(collapseBtn).toHaveAttribute("aria-expanded", "true");
    await user.click(collapseBtn);
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );

    await user.click(within(primaryNav).getByRole("link", { name: "Observability" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Observability" })).toBeInTheDocument();
    });
    expect(screen.getByRole("heading", { name: "Time-Series Telemetry" })).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "Incidents" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Incidents" })).toBeInTheDocument();
    });
    expect(screen.getByRole("heading", { name: "Incident Queue" })).toBeInTheDocument();

    await user.click(within(primaryNav).getByRole("link", { name: "FinOps" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "FinOps" })).toBeInTheDocument();
    });
    expect(screen.getByText(/Insufficient permissions/i)).toBeInTheDocument();

    await user.click(within(primaryNav).getByRole("link", { name: "CI/CD" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "CI/CD" })).toBeInTheDocument();
    });
    expect(screen.getByText(/Insufficient permissions/i)).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "Settings" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Settings" })).toBeInTheDocument();
    });
    expect(screen.getByText("Active Session Identity")).toBeInTheDocument();
    expect(screen.getByText("health:read")).toBeInTheDocument();
    expect(screen.queryByText("csrf-shell-test")).not.toBeInTheDocument();
  });

  it("renders NotFoundPage for unknown authenticated paths", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            user: {
              id: "u-1",
              username: "admin",
              role: "admin",
              permissions: ["health:read"],
              is_active: true,
            },
            csrf_token: "csrf-404",
            expires_at: "2026-12-03T00:00:00+00:00",
          }),
          { status: 200 },
        ),
      ),
    );

    renderAppAt("/unknown-section");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    });
  });

  it("shows recoverable connection error on ProtectedRoute and retries /auth/me", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("Connection refused"))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            user: {
              id: "u-1",
              username: "admin",
              role: "admin",
              permissions: ["health:read"],
              is_active: true,
            },
            csrf_token: "csrf-recovered",
            expires_at: "2026-12-03T00:00:00+00:00",
          }),
          { status: 200 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    renderAppAt("/overview");

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Unable to verify session");
    });

    await user.click(screen.getByRole("button", { name: "Retry connection" }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument();
    });
    const authMeCalls = fetchMock.mock.calls.filter(([url]) => url === "/api/v1/auth/me");
    expect(authMeCalls).toHaveLength(2);
  });

  it("opens MobileNavDrawer, supports Escape and navigation close, restores trigger focus, and reopens", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      mockAuthenticatedApi(
        {
          id: "u-1",
          username: "admin",
          role: "admin",
          permissions: ["health:read"],
          is_active: true,
        },
        "csrf-mobile",
      ),
    );

    // Exercise native <dialog> showModal/close lifecycle inside jsdom as well
    const dialogProto = window.HTMLDialogElement?.prototype;
    if (dialogProto) {
      dialogProto.showModal = function showModal() {
        this.setAttribute("open", "");
      };
      dialogProto.close = function close() {
        this.removeAttribute("open");
      };
    }

    renderAppAt("/overview");
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument();
    });

    const triggerBtn = screen.getByRole("button", { name: "Open navigation menu" });
    expect(triggerBtn).toHaveAttribute("aria-expanded", "false");

    // 1. Open and dismiss with Escape -> focus returns to trigger button
    await user.click(triggerBtn);
    expect(triggerBtn).toHaveAttribute("aria-expanded", "true");
    const closeBtn = screen.getByRole("button", { name: "Close navigation menu" });
    expect(closeBtn).toHaveFocus();

    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(triggerBtn).toHaveAttribute("aria-expanded", "false");
    });
    expect(triggerBtn).toHaveFocus();
    expect(screen.queryByRole("navigation", { name: "Mobile primary navigation" })).not.toBeInTheDocument();

    // 2. Reopen and dismiss via explicit Close button -> focus returns to trigger
    await user.click(triggerBtn);
    expect(triggerBtn).toHaveAttribute("aria-expanded", "true");
    await user.click(screen.getByRole("button", { name: "Close navigation menu" }));
    await waitFor(() => {
      expect(triggerBtn).toHaveAttribute("aria-expanded", "false");
    });
    expect(triggerBtn).toHaveFocus();

    // 3. Reopen and navigate via mobile nav link -> closes drawer, updates route, restores focus
    await user.click(triggerBtn);
    const mobileNav = screen.getByRole("navigation", { name: "Mobile primary navigation" });
    const incidentsLink = Array.from(mobileNav.querySelectorAll("a")).find(
      (a) => a.textContent === "Incidents",
    );
    expect(incidentsLink).toBeTruthy();
    await user.click(incidentsLink!);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Incidents" })).toBeInTheDocument();
    });
    expect(triggerBtn).toHaveAttribute("aria-expanded", "false");
    expect(triggerBtn).toHaveFocus();
  });
});
