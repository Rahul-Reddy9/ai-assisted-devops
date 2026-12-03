import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../app/AuthProvider";
import { AppRoutes } from "../routes/router";

function renderLoginFlow() {
  return render(
    <MemoryRouter initialEntries={["/login"]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe("LoginPage", () => {
  it("validates missing credentials cleanly and renders backend ErrorResponse alerts", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "AUTHENTICATION_REQUIRED",
              message: "Authentication required.",
              request_id: "req-me",
            },
          }),
          { status: 401 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "INVALID_CREDENTIALS",
              message: "Invalid username or password.",
              request_id: "req-bad-login",
            },
          }),
          { status: 401 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    renderLoginFlow();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign in" })).not.toBeDisabled();
    });

    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Enter both your dashboard username and password.",
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await user.type(screen.getByLabelText("Username"), "operator1");
    await user.type(screen.getByLabelText("Password"), "wrong-test-input");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Invalid username or password.");
    });
    expect(screen.getByRole("alert")).toHaveTextContent("req-bad-login");
    expect(screen.getByLabelText("Username")).toHaveAttribute("autocomplete", "username");
    expect(screen.getByLabelText("Password")).toHaveAttribute("autocomplete", "current-password");
  });

  it("renders 429 rate-limit Retry-After guidance and redirects back to requested route after login", async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "AUTHENTICATION_REQUIRED",
              message: "Authentication required.",
              request_id: "req-me-1",
            },
          }),
          { status: 401 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "RATE_LIMIT_EXCEEDED",
              message: "Too many failed login attempts. Try again later.",
              request_id: "req-429-1",
            },
          }),
          { status: 429, headers: { "Retry-After": "45" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            user: {
              id: "u-op",
              username: "operator1",
              role: "operator",
              permissions: ["health:read", "metrics:read"],
              is_active: true,
            },
            csrf_token: "csrf-op-redirect",
            expires_at: "2026-12-03T00:00:00+00:00",
          }),
          { status: 200 },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter initialEntries={["/observability"]}>
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "DevOps AI Dashboard" })).toBeInTheDocument();
    });

    await user.type(screen.getByLabelText("Username"), "operator1");
    await user.type(screen.getByLabelText("Password"), "wrong-test-input");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Too many login attempts");
    });
    expect(screen.getByRole("alert")).toHaveTextContent("Retry in 45s.");
    expect(screen.getByRole("alert")).toHaveTextContent("RATE_LIMIT_EXCEEDED");
    expect(screen.getByRole("alert")).toHaveTextContent("req-429-1");

    await user.type(screen.getByLabelText("Password"), "valid-test-input");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Observability" })).toBeInTheDocument();
    });
  });

  it("displays non-sensitive logoutNotice banner on /login after failed server logout", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn().mockImplementation((input: string) => {
      if (input === "/api/v1/auth/me") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              user: {
                id: "u-1",
                username: "admin",
                role: "admin",
                permissions: ["health:read"],
                is_active: true,
              },
              csrf_token: "csrf-active",
              expires_at: "2026-12-03T00:00:00+00:00",
            }),
            { status: 200 },
          ),
        );
      }
      if (input === "/api/v1/auth/logout") {
        return Promise.reject(new TypeError("Network unreachable"));
      }
      return Promise.resolve(new Response(JSON.stringify({}), { status: 500 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter initialEntries={["/incidents"]}>
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Incidents" })).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: "Sign out" }));

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "DevOps AI Dashboard" })).toBeInTheDocument();
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      "server could not confirm session revocation",
    );
  });
});
