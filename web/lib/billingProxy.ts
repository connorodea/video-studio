import { billingAdmission, billingFailure, parseBillingAccount, parseBillingMutation, parseBillingRedirect, sameOriginBillingRequest } from "./billing";

type Upstream = (path: string, init?: RequestInit) => Promise<Response>;

function json(value: unknown, status = 200): Response {
  return Response.json(value, { status, headers: { "Cache-Control": "no-store" } });
}

function upstreamFailure(res: Response, value: unknown): Response {
  return json(billingFailure(res.status, value), res.status >= 400 && res.status <= 599 ? res.status : 502);
}

/** Only these three native billing operations can pass this authenticated dashboard boundary. */
export async function handleBillingProxy(req: Request, action: string, upstream: Upstream, publicOrigin: string): Promise<Response> {
  const accountRead = req.method === "GET" && action === "account";
  const mutation = req.method === "POST" && (action === "checkout" || action === "portal");
  if ((!accountRead && !mutation) || new URL(req.url).searchParams.size) return json({ error: "Unknown billing route." }, 404);
  try {
    let intent: ReturnType<typeof parseBillingMutation> = null;
    if (mutation) {
      if (!sameOriginBillingRequest(req.headers.get("sec-fetch-site"), req.headers.get("origin"), publicOrigin)) {
        return json({ error: "Cross-origin billing requests are not allowed." }, 403);
      }
      if (!/^application\/json(?:\s*;|$)/i.test(req.headers.get("content-type") ?? "")) {
        return json({ error: "Send a JSON request." }, 415);
      }
      if (Number(req.headers.get("content-length")) > 1024) return json({ error: "Request is too large." }, 413);
      const raw = await req.text();
      if (raw.length > 1024) return json({ error: "Request is too large." }, 413);
      let value: unknown;
      try { value = JSON.parse(raw); } catch { return json({ error: "Invalid JSON request." }, 400); }
      intent = parseBillingMutation(action, value, req.headers.get("idempotency-key"));
      if (!intent) return json({ error: "Invalid billing request or missing checkout attempt." }, 400);
    }
    const signal = AbortSignal.any([req.signal, AbortSignal.timeout(45_000)]);
    const accountRes = await upstream("/v1/account", { signal, redirect: "error" });
    const accountData = await accountRes.json().catch(() => null);
    if (!accountRes.ok) return upstreamFailure(accountRes, accountData);
    const account = parseBillingAccount(accountData);
    if (!account) return json({ error: "The server returned invalid account details." }, 502);
    if (accountRead) return json(account);
    if (!intent) return json({ error: "Invalid billing request." }, 400);
    const refusal = billingAdmission(account, intent);
    if (refusal) return json({ error: refusal.error }, refusal.status);
    const headers = new Headers({ "Content-Type": "application/json", "X-VS-Billing-Test-Only": "1" });
    if (intent.action === "checkout") headers.set("Idempotency-Key", intent.key);
    const result = await upstream(`/v1/billing/${intent.action}`, {
      method: "POST", headers, signal, redirect: "error",
      body: intent.action === "checkout" ? JSON.stringify({ plan: intent.plan }) : "{}",
    });
    const data = await result.json().catch(() => null);
    if (!result.ok) return upstreamFailure(result, data);
    const url = parseBillingRedirect(data, intent.action);
    return url ? json({ url }) : json({ error: "The billing server returned an invalid redirect. Retry the same attempt." }, 502);
  } catch {
    return json({ error: "The billing API could not be reached. Retry to recover your existing attempt." }, 502);
  }
}
