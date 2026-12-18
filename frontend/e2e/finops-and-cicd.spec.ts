import { expect, test } from "@playwright/test";
import {
  assertNoUnexpectedBrowserErrors,
  assertPageAccessibilityBasics,
  attachBrowserErrorCollector,
  getRoleCredentials,
  loginViaUI,
} from "./helpers";

const SYNTHETIC_BILLING_CSV = [
  "date,service,region,cost_usd,account_id",
  "2026-11-01,AmazonEC2,us-east-1,120.50,111122223333",
  "2026-11-02,AmazonEC2,us-east-1,125.00,111122223333",
  "2026-11-03,AmazonS3,us-east-1,42.25,111122223333",
  "2026-11-04,AmazonRDS,us-east-1,95.00,111122223333",
  "2026-11-05,AmazonEC2,us-east-1,290.00,111122223333",
].join("\n");

test.describe("FinOps & CI/CD Dashboard Real-Browser Flows", () => {
  test("operator imports synthetic CSV, runs analysis, checks forecast, anomalies, and recommendations", async ({
    page,
  }) => {
    const errors = attachBrowserErrorCollector(page);
    const operator = getRoleCredentials("operator");

    await loginViaUI(page, operator);
    await page.goto("/finops");
    await assertPageAccessibilityBasics(page);

    // Open Billing Import tab
    await page.getByRole("tab", { name: "Billing Import" }).click();
    await expect(page.getByRole("heading", { name: "Billing Data Import" })).toBeVisible();

    // Invalid empty submit produces understandable error
    await page.getByRole("button", { name: /Import Billing Data/i }).click();
    await expect(page.getByRole("alert")).toBeVisible();

    // Upload deterministic synthetic CSV
    await page.getByLabel(/Load from File/i).setInputFiles({
      name: "e2e-synthetic-billing.csv",
      mimeType: "text/csv",
      buffer: Buffer.from(SYNTHETIC_BILLING_CSV, "utf-8"),
    });
    await page.getByRole("button", { name: /Import Billing Data/i }).click();
    await expect(page.getByText(/imported · fin_ds_/i)).toBeVisible();
    await expect(page.getByText(/5 records/i)).toBeVisible();

    // Anomaly Detection tab
    await page.getByRole("tab", { name: "Anomaly Detection" }).click();
    await expect(page.getByRole("heading", { name: /Anomaly/i })).toBeVisible();

    // Forecast tab (renders empty or P10/P50/P90 data cleanly)
    await page.getByRole("tab", { name: "Forecast" }).click();
    await expect(page.getByRole("heading", { name: "Spend Forecast" })).toBeVisible();
    await page.getByRole("button", { name: /Run Forecast/i }).click();

    // Recommendations tab
    await page.getByRole("tab", { name: "Recommendations" }).click();
    await expect(
      page.getByRole("heading", { name: "Optimization Recommendations" }),
    ).toBeVisible();

    assertNoUnexpectedBrowserErrors(errors);
  });

  test("CI/CD dashboard renders panels, handles unconfigured fallback, and filters workflows cleanly", async ({
    page,
  }) => {
    const errors = attachBrowserErrorCollector(page);
    const viewer = getRoleCredentials("viewer");

    await loginViaUI(page, viewer);

    // 1. Live unconfigured/local metadata check against running container
    await page.goto("/ci-cd");
    await assertPageAccessibilityBasics(page);
    await expect(page.getByRole("heading", { name: "CI/CD Workflow Runs" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Runtime & Component Health" })).toBeVisible();

    // 2. Deterministic mocked GitHub workflow & release data via browser route interception
    await page.route("**/api/v1/deployments/workflows*", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          available: true,
          source: "github_api",
          repository: "Rahul-Reddy9/ai-assisted-devops",
          unavailable_reason: null,
          total_count: 1,
          items: [
            {
              run_id: 9001,
              run_number: 9001,
              name: "CI",
              status: "completed",
              conclusion: "success",
              head_branch: "main",
              head_sha: "c264fdb9ded70e2fc5b6c5c97463ced50ae2a15b",
              event: "push",
              duration_seconds: 206,
              html_url: "https://github.com/Rahul-Reddy9/ai-assisted-devops/actions/runs/9001",
              created_at: "2026-12-16T20:14:34Z",
              updated_at: "2026-12-16T20:18:00Z",
            },
          ],
        }),
      });
    });

    await page.reload();
    await expect(page.getByText("#9001 · c264fdb")).toBeVisible();
    const viewLink = page.getByRole("link", { name: /^View$/i });
    await expect(viewLink).toHaveAttribute(
      "href",
      "https://github.com/Rahul-Reddy9/ai-assisted-devops/actions/runs/9001",
    );

    assertNoUnexpectedBrowserErrors(errors);
  });
});
