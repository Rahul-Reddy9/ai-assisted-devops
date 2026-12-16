import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../app/AuthProvider";
import { AppRoutes } from "../routes/router";

function renderCiCdRoute() {
  return render(
    <MemoryRouter initialEntries={["/ci-cd"]}>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </MemoryRouter>,
  );
}

const RUNTIME_META = {
  service: "devops-ai",
  version: "0.1.0",
  app_env: "testing",
  vector_store: "chroma",
  github_repository: "Rahul-Reddy9/ai-assisted-devops",
  github_token_configured: true,
  git_sha: "56e75aa5f05bb821da644e007c2183ead12d606b",
  image_digest: "sha256:526874aae85ca9659a7fe00732823490a054476ebc3b6b7632fb45f011478b27",
  collected_at: "2026-12-16T18:00:00Z",
};

describe("CiCdPage", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders permission error when deployments:read is missing", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            user: {
              id: "u-noperms",
              username: "limited",
              role: "viewer",
              permissions: ["health:read"],
              is_active: true,
            },
            csrf_token: "csrf-1",
            expires_at: "2026-12-17T00:00:00Z",
          }),
          { status: 200 },
        ),
      ),
    );

    renderCiCdRoute();

    await waitFor(() => {
      expect(screen.getByText("Insufficient permissions")).toBeInTheDocument();
    });
  });

  it("renders overview, workflow filtering, pagination, releases, clipboard, health probe, and error retry", async () => {
    const user = userEvent.setup({ delay: null });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    let failFirstWorkflows = true;
    const workflowItems = Array.from({ length: 10 }, (_, idx) => ({
      run_id: 5000 + idx,
      name: idx === 0 ? "CI" : `Workflow-${idx}`,
      workflow_id: 100 + idx,
      status: "completed",
      conclusion: idx === 1 ? "custom_unknown_state" : "success",
      branch: "main",
      head_sha: "56e75aa5f05bb821da644e007c2183ead12d606b",
      event: "push",
      html_url:
        idx === 0
          ? "https://github.com/Rahul-Reddy9/ai-assisted-devops/actions/runs/5000"
          : "javascript:alert(1)",
      created_at: "2026-12-16T16:43:55Z",
      updated_at: "2026-12-16T16:45:41Z",
    }));

    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((input: string) => {
        if (input === "/api/v1/auth/me") {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                user: {
                  id: "u-viewer",
                  username: "viewer1",
                  role: "viewer",
                  permissions: ["deployments:read"],
                  is_active: true,
                },
                csrf_token: "csrf-v",
                expires_at: "2026-12-17T00:00:00Z",
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/deployments/workflows")) {
          if (failFirstWorkflows) {
            failFirstWorkflows = false;
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  error: {
                    code: "INTERNAL_SERVER_ERROR",
                    message: "Temporary error",
                    request_id: "req-wf-500",
                  },
                }),
                { status: 500 },
              ),
            );
          }
          return Promise.resolve(
            new Response(
              JSON.stringify({
                source: "github_api",
                unavailable_reason: null,
                repository: "Rahul-Reddy9/ai-assisted-devops",
                total: workflowItems.length,
                items: workflowItems,
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/deployments/releases")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                source: "github_api",
                unavailable_reason: null,
                repository: "Rahul-Reddy9/ai-assisted-devops",
                total: 1,
                items: [
                  {
                    tag_name: "v0.1.0",
                    name: "Release v0.1.0",
                    prerelease: false,
                    draft: false,
                    published_at: "2026-12-16T16:46:00Z",
                    html_url: "https://github.com/Rahul-Reddy9/ai-assisted-devops/releases/tag/v0.1.0",
                    target_commitish: "main",
                  },
                ],
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/deployments/health")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                overall_status: "healthy",
                collected_at: "2026-12-16T18:00:00Z",
                runtime: RUNTIME_META,
                components: [{ name: "api", status: "healthy", detail: "FastAPI ready" }],
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/deployments?")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                source: "github_api",
                unavailable_reason: null,
                runtime: RUNTIME_META,
                recent_workflows: [workflowItems[0]],
                latest_release: {
                  tag_name: "v0.1.0",
                  name: "Release v0.1.0",
                  prerelease: false,
                  draft: false,
                  published_at: "2026-12-16T16:46:00Z",
                  html_url: "https://github.com/Rahul-Reddy9/ai-assisted-devops/releases/tag/v0.1.0",
                  target_commitish: "main",
                },
              }),
              { status: 200 },
            ),
          );
        }
        return Promise.resolve(new Response("Not found", { status: 404 }));
      }),
    );

    renderCiCdRoute();

    // Independent section error isolation: releases & overview load even while workflows fails
    await waitFor(() => {
      expect(screen.getByText("Failed to load workflow runs")).toBeInTheDocument();
    });
    expect(screen.getAllByText("Release v0.1.0").length).toBeGreaterThanOrEqual(1);

    // Retry workflows
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(screen.getByText("#5000 · 56e75aa")).toBeInTheDocument();
    });

    // Unknown status fallback renders raw label safely
    expect(screen.getByText("custom_unknown_state")).toBeInTheDocument();

    // Valid HTTPS link rendered; javascript: URL blocked
    const viewLinks = screen.getAllByRole("link", { name: /^View$/i });
    expect(viewLinks).toHaveLength(1);
    expect(viewLinks[0]).toHaveAttribute(
      "href",
      "https://github.com/Rahul-Reddy9/ai-assisted-devops/actions/runs/5000",
    );

    // Copy image digest
    await user.click(screen.getByRole("button", { name: "Copy image digest" }));
    expect(writeText).toHaveBeenCalledWith(RUNTIME_META.image_digest);
    await waitFor(() => {
      expect(screen.getByText("Copied")).toBeInTheDocument();
    });

    // Filter & Load More
    await user.type(screen.getByLabelText("Branch"), "main");
    await user.click(screen.getByRole("button", { name: "Apply Filters" }));
    await user.click(screen.getByRole("button", { name: "Load More Workflows" }));

    // Force health probe
    await user.click(screen.getByRole("button", { name: "Probe Health" }));
    await waitFor(() => {
      expect(screen.getByText("FastAPI ready")).toBeInTheDocument();
    });
  });

  it("renders unavailable state cleanly when GitHub integration is unconfigured", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((input: string) => {
        if (input === "/api/v1/auth/me") {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                user: {
                  id: "u-v",
                  username: "viewer1",
                  role: "viewer",
                  permissions: ["deployments:read"],
                  is_active: true,
                },
                csrf_token: "csrf-v",
                expires_at: "2026-12-17T00:00:00Z",
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/deployments/workflows")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                source: "unavailable",
                unavailable_reason: "GITHUB_REPOSITORY unset",
                repository: null,
                total: 0,
                items: [],
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/deployments/releases")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                source: "unavailable",
                unavailable_reason: "GITHUB_REPOSITORY unset",
                repository: null,
                total: 0,
                items: [],
              }),
              { status: 200 },
            ),
          );
        }
        if (input.startsWith("/api/v1/deployments/health")) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                overall_status: "degraded",
                collected_at: "2026-12-16T18:00:00Z",
                runtime: { ...RUNTIME_META, github_repository: null, image_digest: null },
                components: [],
              }),
              { status: 200 },
            ),
          );
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              source: "local_metadata",
              unavailable_reason: "GITHUB_REPOSITORY unset",
              runtime: { ...RUNTIME_META, github_repository: null, image_digest: null },
              recent_workflows: [],
              latest_release: null,
            }),
            { status: 200 },
          ),
        );
      }),
    );

    renderCiCdRoute();

    await waitFor(() => {
      expect(screen.getByText("Workflow data unavailable")).toBeInTheDocument();
    });
    expect(screen.getByText("Release data unavailable")).toBeInTheDocument();
    expect(screen.getByText("No component probes reported")).toBeInTheDocument();
  });
});
