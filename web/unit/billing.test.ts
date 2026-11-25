import { test } from "@playwright/test";
import assert from "node:assert/strict";
import { billingAdmission, billingFailure, billingReturnStatus, checkoutAttempt, parseBillingAccount,
  parseBillingMutation, parseBillingRedirect, retireCheckoutAttempt, sameOriginBillingRequest, type BillingAccount } from "../lib/billing";

const tenant = "10000000-0000-4000-8000-000000000001";
const other = "10000000-0000-4000-8000-000000000002";
const key = "20000000-0000-4000-8000-000000000001";
const nextKey = "20000000-0000-4000-8000-000000000002";
const account: BillingAccount = { tenant_id: tenant, plan: "free",
  limits: { monthly_render_seconds: 300, max_concurrent_jobs: 1, max_video_seconds: 60, max_upload_seconds: 120 },
  usage: { period_start: "2026-11-01", period_end: "2026-12-01", render_seconds_used: 120, render_seconds_reserved: 60, jobs_running: 1 },
  billing: { mode: "test", has_customer: false } };

function storage() {
  const rows = new Map<string, string>();
  return { rows, getItem: (k: string) => rows.get(k) ?? null, setItem: (k: string, v: string) => { rows.set(k, v); }, removeItem: (k: string) => { rows.delete(k); } };
}

test("account usage is exact and unknown fields are not forwarded", () => {
  assert.deepEqual(parseBillingAccount({ ...account, stripe_customer_id: "private", billing: { ...account.billing, secret: "private" } }), account);
  for (const invalid of [null, { ...account, tenant_id: "../other" }, { ...account, billing: null },
    { ...account, billing: { mode: "live", has_customer: true } }, { ...account, usage: { ...account.usage, render_seconds_reserved: undefined } },
    { ...account, usage: { ...account.usage, render_seconds_used: -1 } }, { ...account, usage: { ...account.usage, period_start: "2026-02-30" } },
    { ...account, limits: { ...account.limits, max_upload_seconds: 0 } }]) assert.equal(parseBillingAccount(invalid), null);
});

test("mutation contract rejects arbitrary fields, invalid plans and missing attempt IDs", () => {
  assert.deepEqual(parseBillingMutation("checkout", { tenant_id: tenant, plan: "pro" }, key), { action: "checkout", tenantId: tenant, plan: "pro", key });
  assert.deepEqual(parseBillingMutation("portal", { tenant_id: tenant }, null), { action: "portal", tenantId: tenant });
  for (const value of [null, [], { tenant_id: tenant, plan: "free" }, { tenant_id: tenant, plan: "pro", url: "https://other.example" }, { tenant_id: "../other", plan: "pro" }]) assert.equal(parseBillingMutation("checkout", value, key), null);
  assert.equal(parseBillingMutation("checkout", { tenant_id: tenant, plan: "pro" }, null), null);
  assert.equal(parseBillingMutation("portal", { tenant_id: tenant }, key), null);
  assert.equal(parseBillingMutation("portal", { tenant_id: tenant, plan: "pro" }, null), null);
});

test("admission is tenant-bound and test-mode-only", () => {
  const checkout = parseBillingMutation("checkout", { tenant_id: tenant, plan: "pro" }, key)!;
  const portal = parseBillingMutation("portal", { tenant_id: tenant }, null)!;
  assert.equal(billingAdmission(account, checkout), null);
  assert.equal(billingAdmission({ ...account, tenant_id: other }, checkout)?.status, 409);
  assert.equal(billingAdmission({ ...account, plan: "pro" }, checkout)?.status, 409);
  assert.equal(billingAdmission(account, portal)?.status, 409);
  assert.equal(billingAdmission({ ...account, billing: { mode: "test", has_customer: true } }, portal), null);
  for (const mode of ["held", "disabled"] as const) for (const mutation of [checkout, portal]) {
    assert.equal(billingAdmission({ ...account, billing: { mode, has_customer: true } }, mutation)?.status, 503);
  }
});

test("cross-origin mutations are refused including same-site subdomains", () => {
  const origin = "https://studio.example";
  assert.equal(sameOriginBillingRequest("same-origin", origin, origin), true);
  assert.equal(sameOriginBillingRequest(null, origin, origin), true);
  for (const site of ["cross-site", "same-site", "none"]) assert.equal(sameOriginBillingRequest(site, origin, origin), false);
  assert.equal(sameOriginBillingRequest(null, null, origin), false);
  assert.equal(sameOriginBillingRequest(null, "https://other.example", origin), false);
});

test("redirect validation preserves checkout fragments and rejects unsafe destinations", () => {
  const url = "https://checkout.stripe.test/c/pay/cs_test_123#opaque%2Ftoken";
  assert.equal(parseBillingRedirect({ url }, "checkout"), url);
  assert.equal(parseBillingRedirect({ url }, "portal"), null);
  assert.equal(parseBillingRedirect({ url: "https://billing.stripe.test:443/session" }, "portal"), "https://billing.stripe.test:443/session");
  for (const url of ["javascript:alert(1)", "http://stripe.test", "https:///stripe.test", "https://user@stripe.test", "https://@stripe.test", "https://stripe.test:444/", "https://stripe.test/a b", "https://stripe.test\\evil", "https://stripe.test/\u0000"]) assert.equal(parseBillingRedirect({ url }, "checkout"), null);
});

test("checkout keys survive reload, stay tenant/plan-scoped and fail closed on storage errors", () => {
  const store = storage();
  assert.equal(checkoutAttempt(store, tenant, "pro", () => key), key);
  assert.equal(checkoutAttempt(store, tenant, "pro", () => { throw new Error("unexpected new key"); }), key);
  assert.equal(checkoutAttempt(store, tenant, "business", () => nextKey), nextKey);
  assert.equal(checkoutAttempt(store, other, "pro", () => nextKey), nextKey);
  assert.throws(() => checkoutAttempt({ ...store, setItem: () => { throw new Error("blocked"); } }, other, "business", () => key));
  store.setItem(`vs.billing.checkout.v1.${tenant}.pro`, "broken");
  assert.throws(() => checkoutAttempt(store, tenant, "pro", () => nextKey), /reconciliation/);
});

test("only exact server-confirmed terminal attempts are retired, never automatically resubmitted", () => {
  const store = storage();
  checkoutAttempt(store, tenant, "pro", () => key);
  const ended = billingFailure(409, { detail: "this checkout attempt has ended; start a new checkout" });
  for (const response of [billingFailure(409, { detail: "checkout outcome is unresolved; retry later" }), billingFailure(503, { detail: "private" }), { attempt_ended: true, error: "untrusted" }]) {
    assert.equal(retireCheckoutAttempt(store, tenant, "pro", key, 409, response), false);
  }
  assert.equal(retireCheckoutAttempt(store, tenant, "pro", nextKey, 409, ended), false);
  assert.equal(retireCheckoutAttempt(store, tenant, "pro", key, 200, ended), false);
  assert.equal(retireCheckoutAttempt(store, tenant, "pro", key, 409, ended), true);
  assert.equal(checkoutAttempt(store, tenant, "pro", () => nextKey), nextKey);
  assert.doesNotMatch(billingFailure(502, { detail: "secret-provider-response" }).error, /secret-provider/);
});

test("return status is only a navigation hint, never an entitlement", () => {
  assert.equal(billingReturnStatus(new URLSearchParams("billing=success")), "success");
  assert.equal(billingReturnStatus(new URLSearchParams("billing=cancelled")), "cancelled");
  for (const query of ["billing=success&billing=cancelled", "billing=paid", "plan=pro", "billing=javascript:alert(1)"]) assert.equal(billingReturnStatus(new URLSearchParams(query)), null);
});
