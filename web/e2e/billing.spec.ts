import { expect, test } from "@playwright/test";
import type { BillingAccount } from "../lib/billing";

const tenant = "10000000-0000-4000-8000-000000000001";
function account(plan = "free", mode: BillingAccount["billing"]["mode"] = "test"): BillingAccount {
  return {
    tenant_id: tenant, plan,
    limits: { monthly_render_seconds: 300, max_concurrent_jobs: 1, max_video_seconds: 60, max_upload_seconds: 120 },
    usage: { period_start: "2026-11-01", period_end: "2026-12-01", render_seconds_used: 60, render_seconds_reserved: 30, jobs_running: 1 },
    billing: { mode, has_customer: plan !== "free" },
  };
}

test("checkout recovery keeps its key across reload and only a refreshed server plan grants entitlement", async ({ page, context, baseURL }) => {
  await context.addCookies([{ name: "vs_key", value: "synthetic-billing-test-key", url: baseURL! }]);
  let current = account();
  const keys: string[] = [];
  await page.route("**/api/billing/account", route => route.fulfill({ json: current }));
  await page.route("**/api/billing/checkout", async route => {
    keys.push(route.request().headers()["idempotency-key"]);
    expect(route.request().postDataJSON()).toEqual({ tenant_id: tenant, plan: "pro" });
    if (keys.length === 1) await route.fulfill({ status: 502, json: { error: "Simulated lost response" } });
    else await route.fulfill({ json: { url: "https://checkout.stripe.test/session" } });
  });
  await page.route("https://checkout.stripe.test/**", route => route.fulfill({ contentType: "text/html", body: "<h1>Mock checkout</h1>" }));
  await page.route("**/api/billing/portal", route => route.fulfill({ json: { url: "https://billing.stripe.test/session" } }));
  await page.route("https://billing.stripe.test/**", route => route.fulfill({ contentType: "text/html", body: "<h1>Mock portal</h1>" }));
  await page.goto("/settings#billing");
  await page.getByRole("button", { name: "Refresh account" }).click();
  await expect(page.getByTestId("billing-plan")).toHaveText("free");
  await expect(page.getByText("Clip render reserved")).toBeVisible();
  await page.getByRole("button", { name: "Choose Pro" }).click();
  await expect(page.getByText("Simulated lost response")).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "Refresh account" }).click();
  await page.getByRole("button", { name: "Choose Pro" }).click();
  await expect(page.getByRole("heading", { name: "Mock checkout" })).toBeVisible();
  expect(keys).toHaveLength(2);
  expect(keys[0]).toMatch(/^[0-9a-f-]{36}$/i);
  expect(keys[1]).toBe(keys[0]);
  await page.goto(new URL("/?billing=success", baseURL!).toString());
  await expect(page.getByText("Returning here does not confirm payment.", { exact: false })).toBeVisible();
  await page.getByRole("link", { name: "Continue to billing settings" }).click();
  await page.getByRole("button", { name: "Refresh account" }).click();
  await expect(page.getByTestId("billing-plan")).toHaveText("free");
  current = account("pro");
  await page.getByRole("button", { name: "Refresh account" }).click();
  await expect(page.getByTestId("billing-plan")).toHaveText("pro");
  await expect(page.getByRole("button", { name: "Choose Pro" })).toHaveCount(0);
  await page.getByRole("button", { name: "Manage subscription" }).click();
  await expect(page.getByRole("heading", { name: "Mock portal" })).toBeVisible();
});

test("live billing remains held and unauthenticated returns make no payment assertion", async ({ page, context, baseURL }) => {
  await page.goto("/?billing=success");
  await expect(page.getByRole("heading", { name: "Return from billing" })).toBeVisible();
  await expect(page.getByText("Returning here does not confirm payment.", { exact: false })).toBeVisible();
  await context.addCookies([{ name: "vs_key", value: "synthetic-billing-test-key", url: baseURL! }]);
  await page.route("**/api/billing/account", route => route.fulfill({ json: account("free", "held") }));
  await page.getByRole("link", { name: "Continue to billing settings" }).click();
  await page.getByRole("button", { name: "Refresh account" }).click();
  await expect(page.getByText("Live billing on hold")).toBeVisible();
  await expect(page.getByRole("button", { name: "Choose Pro" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Manage subscription" })).toHaveCount(0);
});
