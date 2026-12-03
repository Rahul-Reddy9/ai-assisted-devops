import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { useAuth } from "../hooks/useAuth";
import { AuthProvider } from "./AuthProvider";

function AuthProbe() {
  const { status, session, bootstrapError, logoutNotice, login, logout } = useAuth();
  return (
    <div>
      <span data-testid="auth-status">{status}</span>
      <span data-testid="auth-user">{session?.user.username ?? "none"}</span>
      <span data-testid="auth-role">{session?.user.role ?? "none"}</span>
      <span data-testid="auth-csrf">{session?.csrfToken ?? "none"}</span>
      <span data-testid="auth-err">{bootstrapError ?? "none"}</span>
      <span data-testid="auth-logout-notice">{logoutNotice ?? "none"}</span>
      <button
        type="button"
        onClick={() => void login({ username: "admin", password: "test-login-input" })}
      >
        Trigger Login
      </button>
      <button type="button" onClick={() => void logout()}>
        Trigger Logout
      </button>
    </div>
  );
}

describe("AuthProvider", () => {
  it("hydrates session via /auth/me without storing tokens in browser storage", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          user: {
            id: "u-1",
            username: "alice",
            role: "operator",
            permissions: ["health:read", "metrics:read"],
            is_active: true,
          },
          csrf_token: "csrf-in-memory-only",
          expires_at: "2026-12-03T00:00:00+00:00",
        }),
        { status: 200 },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AuthProvider>
        <AuthProbe />
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent("authenticated");
    });
    expect(screen.getByTestId("auth-user")).toHaveTextContent("alice");
    expect(screen.getByTestId("auth-role")).toHaveTextContent("operator");
    expect(screen.getByTestId("auth-csrf")).toHaveTextContent("csrf-in-memory-only");
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("handles 401 -> login -> logout with X-CSRF-Token and clears memory state", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "AUTHENTICATION_REQUIRED",
              message: "Authentication required.",
              request_id: "req-1",
            },
          }),
          { status: 401 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            user: {
              id: "u-1",
              username: "admin",
              role: "admin",
              permissions: ["health:read", "users:read"],
              is_active: true,
            },
            csrf_token: "csrf-after-login",
            expires_at: "2026-12-03T00:00:00+00:00",
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "ok" }), { status: 200 }),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AuthProvider>
        <AuthProbe />
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent("unauthenticated");
    });

    await user.click(screen.getByRole("button", { name: "Trigger Login" }));
    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent("authenticated");
    });
    expect(screen.getByTestId("auth-csrf")).toHaveTextContent("csrf-after-login");

    await user.click(screen.getByRole("button", { name: "Trigger Logout" }));
    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent("unauthenticated");
    });
    expect(screen.getByTestId("auth-csrf")).toHaveTextContent("none");

    const logoutCall = fetchMock.mock.calls[2];
    expect(logoutCall?.[0]).toBe("/api/v1/auth/logout");
    expect(((logoutCall?.[1] as RequestInit).headers as Headers).get("X-CSRF-Token")).toBe(
      "csrf-after-login",
    );
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("exposes error status when /auth/me fails due to backend outage", async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AuthProvider>
        <AuthProbe />
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent("error");
    });
    expect(screen.getByTestId("auth-err")).toHaveTextContent("Unable to reach the DevOps AI API server");
  });

  it("clears memory state and exposes non-sensitive notice when server logout fails", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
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
            csrf_token: "csrf-before-failed-logout",
            expires_at: "2026-12-03T00:00:00+00:00",
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "INTERNAL_SERVER_ERROR",
              message: "Internal Server Error",
              request_id: "req-logout-500",
            },
          }),
          { status: 500 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <AuthProvider>
        <AuthProbe />
      </AuthProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent("authenticated");
    });

    await user.click(screen.getByRole("button", { name: "Trigger Logout" }));
    await waitFor(() => {
      expect(screen.getByTestId("auth-status")).toHaveTextContent("unauthenticated");
    });

    expect(screen.getByTestId("auth-csrf")).toHaveTextContent("none");
    expect(screen.getByTestId("auth-logout-notice")).toHaveTextContent(
      "server could not confirm session revocation",
    );
    expect(screen.getByTestId("auth-logout-notice")).not.toHaveTextContent("csrf-before-failed-logout");
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });
});
