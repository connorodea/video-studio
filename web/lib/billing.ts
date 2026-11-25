export type PaidPlan = "pro" | "business";
export type BillingAction = "checkout" | "portal";
export type BillingMode = "disabled" | "test" | "held";

export interface BillingAccount {
  tenant_id: string;
  plan: string;
  limits: {
    monthly_render_seconds: number;
    max_concurrent_jobs: number;
    max_video_seconds: number;
    max_upload_seconds: number;
  };
  usage: {
    period_start: string;
    period_end: string;
    render_seconds_used: number;
    render_seconds_reserved: number;
    jobs_running: number;
  };
  billing: { mode: BillingMode; has_customer: boolean };
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ENDED = "this checkout attempt has ended; start a new checkout";

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

export function isBillingId(value: unknown): value is string {
  return typeof value === "string" && UUID.test(value);
}

function nonnegative(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function positive(value: unknown): value is number {
  return nonnegative(value) && value > 0;
}

function date(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

export function parseBillingAccount(value: unknown): BillingAccount | null {
  const row = record(value);
  const limits = record(row?.limits), usage = record(row?.usage), billing = record(row?.billing);
  if (!row || !isBillingId(row.tenant_id) || typeof row.plan !== "string" || !row.plan || !limits || !usage || !billing ||
      !positive(limits.monthly_render_seconds) || !positive(limits.max_concurrent_jobs) ||
      !positive(limits.max_video_seconds) || !positive(limits.max_upload_seconds) ||
      !date(usage.period_start) || !date(usage.period_end) || usage.period_start >= usage.period_end ||
      !nonnegative(usage.render_seconds_used) || !nonnegative(usage.render_seconds_reserved) || !nonnegative(usage.jobs_running) ||
      (billing.mode !== "test" && billing.mode !== "disabled" && billing.mode !== "held") || typeof billing.has_customer !== "boolean") return null;
  // Project only customer-visible values; never forward arbitrary upstream fields.
  return {
    tenant_id: row.tenant_id, plan: row.plan,
    limits: { monthly_render_seconds: limits.monthly_render_seconds, max_concurrent_jobs: limits.max_concurrent_jobs,
      max_video_seconds: limits.max_video_seconds, max_upload_seconds: limits.max_upload_seconds },
    usage: { period_start: usage.period_start, period_end: usage.period_end, render_seconds_used: usage.render_seconds_used,
      render_seconds_reserved: usage.render_seconds_reserved, jobs_running: usage.jobs_running },
    billing: { mode: billing.mode, has_customer: billing.has_customer },
  };
}

export function isPaidPlan(value: unknown): value is PaidPlan {
  return value === "pro" || value === "business";
}

export type BillingMutation = { action: "checkout"; tenantId: string; plan: PaidPlan; key: string }
  | { action: "portal"; tenantId: string };

export function parseBillingMutation(action: BillingAction, value: unknown, key: string | null): BillingMutation | null {
  const body = record(value);
  if (!body || !isBillingId(body.tenant_id)) return null;
  if (action === "checkout") {
    if (Object.keys(body).length !== 2 || !isPaidPlan(body.plan) || !isBillingId(key)) return null;
    return { action, tenantId: body.tenant_id, plan: body.plan, key };
  }
  return Object.keys(body).length === 1 && key === null ? { action, tenantId: body.tenant_id } : null;
}

export function billingAdmission(account: BillingAccount, mutation: BillingMutation): { status: number; error: string } | null {
  if (account.tenant_id !== mutation.tenantId) return { status: 409, error: "Your workspace changed. Refresh your account before continuing." };
  if (account.billing.mode !== "test") return { status: 503, error: "Dashboard billing is available only in test mode." };
  if (mutation.action === "checkout" && account.plan !== "free") return { status: 409, error: "Manage your existing subscription in the billing portal." };
  if (mutation.action === "portal" && !account.billing.has_customer) return { status: 409, error: "No billing account yet; start a checkout first." };
  return null;
}

export function sameOriginBillingRequest(site: string | null, origin: string | null, publicOrigin: string): boolean {
  // Fetch Metadata is a browser-controlled header. Older clients must send the exact public Origin.
  return site !== null ? site === "same-origin" : origin === publicOrigin;
}

export function parseBillingRedirect(value: unknown, action: BillingAction): string | null {
  const url = record(value)?.url;
  if (typeof url !== "string" || !/^https:\/\/[^/?#]/.test(url) || /[\s\\]/u.test(url) ||
      [...url].some(c => c.charCodeAt(0) < 32 || c.charCodeAt(0) === 127)) return null;
  try {
    const parsed = new URL(url);
    const authority = url.slice(8).split(/[/?#]/, 1)[0];
    if (!parsed.hostname || parsed.protocol !== "https:" || parsed.username || parsed.password || authority.includes("@") || parsed.port ||
        (action === "portal" && url.includes("#"))) return null;
    return url;
  } catch { return null; }
}

export function billingFailure(status: number, value: unknown): { error: string; attempt_ended?: true } {
  const detail = record(value)?.detail;
  if (status === 409 && typeof detail === "string" && detail.length <= 500) {
    return detail === ENDED ? { error: detail, attempt_ended: true } : { error: detail };
  }
  if (status === 401) return { error: "Your session expired. Log in again and retry." };
  if (status === 429) return { error: "Billing is busy. Wait a moment and retry the same attempt." };
  return { error: "Billing is unavailable right now. Retry to recover your existing attempt." };
}

type AttemptStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;
function attemptSlot(tenant: string, plan: PaidPlan): string {
  if (!isBillingId(tenant) || !isPaidPlan(plan)) throw new Error("Invalid checkout identity.");
  return `vs.billing.checkout.v1.${tenant}.${plan}`;
}

/** Persist the key before the POST. A failed write or invalid existing key never admits a new request. */
export function checkoutAttempt(storage: AttemptStorage, tenant: string, plan: PaidPlan, randomUUID: () => string): string {
  const slot = attemptSlot(tenant, plan);
  const saved = storage.getItem(slot);
  if (saved !== null) {
    if (!isBillingId(saved)) throw new Error("Stored checkout attempt is invalid. Billing reconciliation is required.");
    return saved;
  }
  const key = randomUUID();
  if (!isBillingId(key)) throw new Error("Could not generate a checkout attempt.");
  storage.setItem(slot, key);
  if (storage.getItem(slot) !== key) throw new Error("Could not save the checkout attempt. Retry to recover it.");
  return key;
}

/** Forget only an exact attempt after the server has explicitly confirmed it ended. */
export function retireCheckoutAttempt(storage: AttemptStorage, tenant: string, plan: PaidPlan, key: string, status: number, value: unknown): boolean {
  if (status !== 409 || record(value)?.attempt_ended !== true || record(value)?.error !== ENDED) return false;
  const slot = attemptSlot(tenant, plan);
  if (storage.getItem(slot) !== key) return false;
  storage.removeItem(slot);
  return true;
}

export function billingReturnStatus(query: URLSearchParams): "success" | "cancelled" | null {
  const values = query.getAll("billing");
  return values.length === 1 && (values[0] === "success" || values[0] === "cancelled") ? values[0] : null;
}
