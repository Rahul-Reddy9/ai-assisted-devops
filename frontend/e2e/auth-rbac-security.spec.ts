import { expect, test } from "@playwright/test";
import {
  assertNoUnexpectedBrowserErrors,
  assertPageAccessibilityBasics,
  attachBrowserErrorCollector,
  getRoleCredentials,
  loginViaUI,
} from "./helpers";

test.describe("Authentication, Sessions, RBAC, CSRF & Origin Enforcement", () => {
  test("unauthenticated access redirects to login and rejects invalid credentials", async ({
    page,
  }) => {
    const errors = attachBrowserErrorCollector(page);

    await page.goto("/finops");
    await expect(page).toHaveURL(/\/login$/);
    await assertPageAccessibilityBasics(page);

    // Keyboard navigation on login form
    await page.getByLabel("Username").focus();
    await page.keyboard.type("nonexistent_e2e_user");
    await page.keyboard.press("Tab");
    await page.keyboard.type("InvalidPassword123!");
    await page.getByRole("button", { name: /^Sign in$/i }).click();

    await expect(page.getByRole("alert")).toBeVisible();
    await expect(page).toHaveURL(/\/login$/);

    // Console error is expected from browser on 401 fetch response; assert no pageerror or 5xx
    expect(errors.pageErrors).toEqual([]);
    expect(errors.serverErrors).toEqual([]);
  });

  test("viewer session lifecycle, cookie attributes, navigation, RBAC, and logout", async ({
    page,
    context,
  }) => {
    const errors = attachBrowserErrorCollector(page);
    const viewer = getRoleCredentials("viewer");

    await loginViaUI(page, viewer);

    // Verify HttpOnly session cookie attributes without logging cookie values
    const cookies = await context.cookies();
    const sessionCookie = cookies.find((c) => c.name === "devops_ai_session");
    expect(sessionCookie).toBeDefined();
    expect(sessionCookie?.httpOnly).toBe(true);
    expect(sessionCookie?.sameSite).toBe("Lax");

    // Navigate across protected routes and verify session persists
    await page.getByRole("link", { name: "FinOps" }).click();
    await expect(page).toHaveURL(/\/finops$/);
    await assertPageAccessibilityBasics(page);
    await expect(page.getByText("Read-only access")).toBeVisible();

    // Direct API POST as viewer is rejected with 403 (even with valid CSRF & Origin)
    const origin = new URL(page.url()).origin;
    const csrfResp = await page.request.get("/api/v1/auth/me");
    expect(csrfResp.status()).toBe(200);
    const meBody = (await csrfResp.json()) as { csrf_token: string };

    const viewerAnalyzeResp = await page.request.post("/api/v1/finops/analyze", {
      headers: {
        Origin: origin,
        "X-CSRF-Token": meBody.csrf_token,
      },
      data: { dataset_id: "nonexistent" },
    });
    expect(viewerAnalyzeResp.status()).toBe(403);

    // Navigate to CI/CD (viewer has deployments:read)
    await page.getByRole("link", { name: "CI/CD" }).click();
    await expect(page).toHaveURL(/\/ci-cd$/);
    await assertPageAccessibilityBasics(page);

    // Logout invalidates session
    await page.getByRole("button", { name: /Sign out/i }).click();
    await expect(page).toHaveURL(/\/login$/);

    await page.goto("/ci-cd");
    await expect(page).toHaveURL(/\/login$/);

    expect(errors.pageErrors).toEqual([]);
    expect(errors.serverErrors).toEqual([]);
  });

  test("operator and admin CSRF and untrusted Origin enforcement", async ({ page }) => {
    const errors = attachBrowserErrorCollector(page);
    const operator = getRoleCredentials("operator");

    await loginViaUI(page, operator);
    const origin = new URL(page.url()).origin;

    const meResp = await page.request.get("/api/v1/auth/me");
    expect(meResp.status()).toBe(200);
    const meBody = (await meResp.json()) as { csrf_token: string };
    expect(typeof meBody.csrf_token).toBe("string");

    // Missing X-CSRF-Token -> 403
    const noCsrf = await page.request.post("/api/v1/finops/analyze", {
      headers: { Origin: origin },
      data: { dataset_id: "nonexistent" },
    });
    expect(noCsrf.status()).toBe(403);

    // Untrusted Origin -> 403
    const badOrigin = await page.request.post("/api/v1/finops/analyze", {
      headers: {
        Origin: "https://evil.example",
        "X-CSRF-Token": meBody.csrf_token,
      },
      data: { dataset_id: "nonexistent" },
    });
    expect(badOrigin.status()).toBe(403);

    // Valid CSRF + Origin passes auth/CSRF and reaches validation (422 for missing dataset)
    const validReq = await page.request.post("/api/v1/finops/analyze", {
      headers: {
        Origin: origin,
        "X-CSRF-Token": meBody.csrf_token,
      },
      data: { dataset_id: "nonexistent" },
    });
    expect([404, 422]).toContain(validReq.status());

    // Admin login & access check
    await page.getByRole("button", { name: /Sign out/i }).click();
    await expect(page).toHaveURL(/\/login$/);

    const admin = getRoleCredentials("admin");
    await loginViaUI(page, admin);
    await page.goto("/finops");
    await expect(page.getByRole("tab", { name: "Billing Import" })).toBeVisible();
    await assertNoUnexpectedBrowserErrors(errors);
  });
});
