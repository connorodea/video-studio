import { test } from "@playwright/test";
import assert from "node:assert/strict";
import { handleBillingProxy } from "../lib/billingProxy";
import type { BillingAccount } from "../lib/billing";

const origin = "https://studio.example";
const tenant = "10000000-0000-4000-8000-000000000001";
const other = "10000000-0000-4000-8000-000000000002";
const key = "20000000-0000-4000-8000-000000000001";
const account: BillingAccount = { tenant_id: tenant, plan: "free",
  limits: { monthly_render_seconds: 300, max_concurrent_jobs: 1, max_video_seconds: 60, max_upload_seconds: 120 },
  usage: { period_start: "2026-11-01", period_end: "2026-12-01", render_seconds_used: 120, render_seconds_reserved: 60, jobs_running: 1 },
  billing: { mode: "test", has_customer: true } };
const redirect = "https://checkout.stripe.test/c/pay/cs_test_123#token%2F";

function request(action: string, body?: unknown, extra: Record<string, string> = {}, query = "") {
  return new Request(`${origin}/api/billing/${action}${query}`, body === undefined ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin", ...extra }, body: JSON.stringify(body),
  });
}

function fake(current: unknown = account, result: () => Response = () => Response.json({ url: redirect })) {
  const calls: { path: string; init?: RequestInit }[] = [];
  return { calls, upstream: async (path: string, init?: RequestInit) => { calls.push({ path, init });
    return path === "/v1/account" ? Response.json(current) : result(); } };
}

test("account is sanitized, authoritative and uncached; no provider request occurs", async () => {
  const f = fake({ ...account, stripe_customer_id: "private", billing: { ...account.billing, secret: "private" } });
  const res = await handleBillingProxy(request("account"), "account", f.upstream, origin);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("Cache-Control"), "no-store");
  assert.deepEqual(await res.json(), account);
  assert.deepEqual(f.calls.map(c => c.path), ["/v1/account"]);
});

test("checkout forwards only the paid plan, original UUID and explicit test-only guard", async () => {
  const f = fake();
  const req = request("checkout", { tenant_id: tenant, plan: "pro" }, { "Idempotency-Key": key, Authorization: "do-not-forward" });
  const res = await handleBillingProxy(req, "checkout", f.upstream, origin);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { url: redirect });
  assert.deepEqual(f.calls.map(c => c.path), ["/v1/account", "/v1/billing/checkout"]);
  const init = f.calls[1].init!;
  assert.deepEqual(JSON.parse(String(init.body)), { plan: "pro" });
  const headers = new Headers(init.headers);
  assert.equal(headers.get("Idempotency-Key"), key);
  assert.equal(headers.get("X-VS-Billing-Test-Only"), "1");
  assert.equal(headers.has("Authorization"), false);
  assert.equal(init.redirect, "error");
});

test("portal forwards no customer ID, provider URL or caller-supplied authorization", async () => {
  const url = "https://billing.stripe.test/session";
  const f = fake(account, () => Response.json({ url, secret: "private" }));
  const res = await handleBillingProxy(request("portal", { tenant_id: tenant }), "portal", f.upstream, origin);
  assert.deepEqual(await res.json(), { url });
  assert.equal(f.calls[1].path, "/v1/billing/portal");
  assert.equal(f.calls[1].init?.body, "{}");
  assert.equal(new Headers(f.calls[1].init?.headers).get("X-VS-Billing-Test-Only"), "1");
});

test("unknown routes, foreign origins, bad content and unkeyed checkout never reach the upstream", async () => {
  const f = fake();
  const cases: [Request, string, number][] = [
    [request("webhook", {}), "webhook", 404], [request("portal"), "portal", 404],
    [request("checkout", { tenant_id: tenant, plan: "pro" }, { "Idempotency-Key": key }, "?tenant=other"), "checkout", 404],
    [request("checkout", { tenant_id: tenant, plan: "pro" }, { "Idempotency-Key": key, "Sec-Fetch-Site": "same-site" }), "checkout", 403],
    [request("checkout", { tenant_id: tenant, plan: "pro" }, { "Idempotency-Key": key, "Content-Type": "text/plain" }), "checkout", 415],
    [request("checkout", { tenant_id: tenant, plan: "pro" }), "checkout", 400],
    [request("portal", { tenant_id: tenant, customer: "cus_other" }), "portal", 400],
  ];
  for (const [req, action, status] of cases) assert.equal((await handleBillingProxy(req, action, f.upstream, origin)).status, status);
  assert.equal(f.calls.length, 0);
});

test("stale tenant, held/disabled billing and paid checkout refuse before the provider", async () => {
  for (const [current, expected] of [[{ ...account, tenant_id: other }, 409],
    [{ ...account, billing: { ...account.billing, mode: "held" } }, 503],
    [{ ...account, billing: { ...account.billing, mode: "disabled" } }, 503],
    [{ ...account, plan: "pro" }, 409]] as const) {
    const f = fake(current);
    const res = await handleBillingProxy(request("checkout", { tenant_id: tenant, plan: "pro" }, { "Idempotency-Key": key }), "checkout", f.upstream, origin);
    assert.equal(res.status, expected);
    assert.deepEqual(f.calls.map(c => c.path), ["/v1/account"]);
  }
});

test("only verified terminal checkout responses permit key retirement; bad redirects and provider errors stay private", async () => {
  const outcomes = [
    [() => Response.json({ detail: "this checkout attempt has ended; start a new checkout" }, { status: 409 }), 409, true],
    [() => Response.json({ detail: "checkout outcome is unresolved; retry later" }, { status: 409 }), 409, false],
    [() => Response.json({ detail: "private-provider-secret" }, { status: 502 }), 502, false],
    [() => Response.json({ url: "javascript:alert(1)" }), 502, false],
  ] as const;
  for (const [result, status, ended] of outcomes) {
    const f = fake(account, result);
    const res = await handleBillingProxy(request("checkout", { tenant_id: tenant, plan: "pro" }, { "Idempotency-Key": key }), "checkout", f.upstream, origin);
    assert.equal(res.status, status);
    const body = await res.json();
    assert.equal(body.attempt_ended === true, ended);
    assert.doesNotMatch(JSON.stringify(body), /private-provider-secret|javascript:/);
  }
});
