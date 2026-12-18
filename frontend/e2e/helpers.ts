import { expect, type Page } from "@playwright/test";

export interface E2ECredentials {
  username: string;
  password: string;
}

export function getRoleCredentials(role: "viewer" | "operator" | "admin"): E2ECredentials {
  const prefix = `E2E_${role.toUpperCase()}`;
  const username = process.env[`${prefix}_USER`];
  const password = process.env[`${prefix}_PASS`];
  if (!username || !password) {
    throw new Error(
      `Missing ${prefix}_USER or ${prefix}_PASS environment variables for Playwright E2E.`,
    );
  }
  return { username, password };
}

export interface BrowserErrorCollector {
  pageErrors: string[];
  consoleErrors: string[];
  serverErrors: string[];
}

export function attachBrowserErrorCollector(page: Page): BrowserErrorCollector {
  const collector: BrowserErrorCollector = {
    pageErrors: [],
    consoleErrors: [],
    serverErrors: [],
  };

  page.on("pageerror", (err) => {
    collector.pageErrors.push(err.message);
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const text = msg.text();
      // Chromium logs a console error on expected 401 bootstrap/unauthenticated /auth/me checks
      if (text.includes("status of 401 (Unauthorized)")) {
        return;
      }
      collector.consoleErrors.push(text);
    }
  });
  page.on("response", (resp) => {
    const url = resp.url();
    if (url.includes("/api/") && resp.status() >= 500) {
      collector.serverErrors.push(`${resp.status()} ${url}`);
    }
  });

  return collector;
}

export function assertNoUnexpectedBrowserErrors(collector: BrowserErrorCollector): void {
  expect(collector.pageErrors, "Uncaught page errors").toEqual([]);
  expect(collector.consoleErrors, "Console errors").toEqual([]);
  expect(collector.serverErrors, "5xx API responses").toEqual([]);
}

export async function loginViaUI(page: Page, creds: E2ECredentials): Promise<void> {
  await page.goto("/login");
  await expect(page.getByRole("heading", { name: "DevOps AI Dashboard" })).toBeVisible();
  await page.getByLabel("Username").fill(creds.username);
  await page.getByLabel("Password").fill(creds.password);
  await page.getByRole("button", { name: /^Sign in$/i }).click();
  await expect(page).not.toHaveURL(/\/login$/);
  await expect(page.getByRole("button", { name: /Sign out/i })).toBeVisible();
}

export async function assertPageAccessibilityBasics(page: Page): Promise<void> {
  await expect(page.locator("main")).toHaveCount(1);
  await expect(page.locator("h1")).toHaveCount(1);
  await expect(page.locator("h1")).toBeVisible();
}
