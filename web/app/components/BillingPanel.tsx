"use client";

import { useRef, useState } from "react";
import { checkoutAttempt, parseBillingAccount, parseBillingRedirect, retireCheckoutAttempt, type BillingAccount, type PaidPlan } from "@/lib/billing";
import { button, Notice } from "./ui";

function duration(seconds: number): string {
  return `${Math.floor(seconds / 60).toLocaleString()}m ${seconds % 60}s`;
}

function errorMessage(value: unknown): string {
  return value && typeof value === "object" && "error" in value && typeof value.error === "string"
    ? value.error : "Billing is unavailable. Retry to recover your existing attempt.";
}

export function BillingPanel({ initial }: { initial: BillingAccount | null }) {
  const [account, setAccount] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false);

  async function refresh() {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/billing/account", { cache: "no-store", redirect: "error", signal: AbortSignal.timeout(45_000) });
      const data: unknown = await res.json().catch(() => null);
      const fresh = res.ok ? parseBillingAccount(data) : null;
      if (!fresh) {
        setAccount(null);
        setError(res.ok ? "The server returned invalid account details." : errorMessage(data));
      } else setAccount(fresh);
    } catch {
      setAccount(null);
      setError("Account details could not be refreshed. Try again.");
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  async function openBilling(plan?: PaidPlan) {
    if (inFlight.current || !account || account.billing.mode !== "test") return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    const action = plan ? "checkout" : "portal";
    let navigating = false;
    let key: string | undefined;
    try {
      const headers = new Headers({ "Content-Type": "application/json" });
      if (plan) {
        key = checkoutAttempt(window.localStorage, account.tenant_id, plan, () => crypto.randomUUID());
        headers.set("Idempotency-Key", key);
      }
      const res = await fetch(`/api/billing/${action}`, {
        method: "POST", headers, body: JSON.stringify({ tenant_id: account.tenant_id, ...(plan ? { plan } : {}) }),
        cache: "no-store", redirect: "error", signal: AbortSignal.timeout(50_000),
      });
      const data: unknown = await res.json().catch(() => null);
      if (!res.ok) {
        if (plan && key) retireCheckoutAttempt(window.localStorage, account.tenant_id, plan, key, res.status, data);
        setError(errorMessage(data));
        return;
      }
      const url = parseBillingRedirect(data, action);
      if (!url) throw new Error("The billing server returned an invalid redirect. Retry the same attempt.");
      window.location.assign(url);
      navigating = true;
    } catch (err) {
      setError(err instanceof Error && err.name === "Error" ? err.message : "Billing could not be reached. Retry to recover your existing attempt.");
    } finally {
      if (!navigating) {
        inFlight.current = false;
        setBusy(false);
      }
    }
  }

  return (
    <div className="space-y-4" aria-busy={busy}>
      {account ? <>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div><p className="text-sm text-muted">Server-reported current plan</p><p className="font-display text-2xl font-semibold capitalize" data-testid="billing-plan">{account.plan}</p></div>
          <span className="rounded-full bg-sunken px-3 py-1 text-xs font-medium text-muted">{account.billing.mode === "test" ? "Stripe test mode" : account.billing.mode === "held" ? "Live billing on hold" : "Billing unavailable"}</span>
        </div>
        <p className="text-xs text-muted">Usage period: {account.usage.period_start} to {account.usage.period_end} (exclusive).</p>
        <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
          {[
            ["Rendered", duration(account.usage.render_seconds_used)],
            ["Clip render reserved", duration(account.usage.render_seconds_reserved)],
            ["Monthly render limit", duration(account.limits.monthly_render_seconds)],
            ["Max source recording", duration(account.limits.max_upload_seconds)],
            ["Max rendered video", duration(account.limits.max_video_seconds)],
            ["Active / queued jobs", String(account.usage.jobs_running)],
          ].map(([label, value]) => <div key={label} className="rounded-lg border border-line p-3"><dt className="text-xs text-muted">{label}</dt><dd className="mt-1 font-medium tabular-nums">{value}</dd></div>)}
        </dl>
        <p className="text-xs text-muted">Concurrent job limit: {account.limits.max_concurrent_jobs}. Reservations shown cover native clip workflows; other queued work may also consume quota.</p>
        {account.billing.mode === "test" ? <>
          <p className="text-sm text-muted">Review subscription pricing and payment details in Stripe test checkout. A checkout return does not change your plan; refresh after the server verifies the subscription.</p>
          <div className="flex flex-wrap gap-2">
            {account.plan === "free" ? <>
              <button type="button" className={button.primary} disabled={busy} onClick={() => void openBilling("pro")}>Choose Pro</button>
              <button type="button" className={button.secondary} disabled={busy} onClick={() => void openBilling("business")}>Choose Business</button>
            </> : null}
            <button type="button" className={button.secondary} disabled={busy || !account.billing.has_customer} onClick={() => void openBilling()}>Manage subscription</button>
          </div>
        </> : <p className="text-sm text-muted">New checkout and portal sessions are disabled outside test mode. Your current plan remains unchanged.</p>}
      </> : <p className="text-sm text-muted">Account details are unavailable. Refresh before starting checkout.</p>}
      {error ? <Notice title="Billing request not completed">{error}</Notice> : null}
      <button type="button" className={button.secondary} disabled={busy} onClick={() => void refresh()}>{busy ? "Please wait…" : "Refresh account"}</button>
    </div>
  );
}
