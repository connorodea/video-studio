# Self-Serve Signup, Subscriptions, and Entitlements

Video Studio supports a self-serve signup and Stripe subscription paywall so users can create an account, pay for a plan via Stripe Checkout, and unlock both the web dashboard and CLI/API.

## Overview

1. **Signup (`POST /v1/auth/signup`)**: creates a `User` (scrypt-hashed password) and a `Tenant` in state `pending_payment` (`plan: "free"`), issues an email verification token (sent via Resend if configured, otherwise logged with its verification URL), sets an `httpOnly` session cookie (`vs_session`), and optionally mints an API key (`mint_api_key: true`) for CLI usage.
2. **Checkout (`POST /v1/billing/checkout`)**: creates a Stripe Customer once per tenant and opens a Stripe Checkout subscription session using plan price IDs / lookup keys from configuration (never hard-coded dollar amounts).
3. **Webhooks (`POST /v1/billing/webhook`)**: verifies Stripe's `v1` HMAC-SHA256 signature and timestamp tolerance, deduplicates every `event.id` atomically in `stripe_events`, and updates tenant plan and `billing_status`:
   - `checkout.session.completed` (`mode=subscription`, paid) → `billing_status = "active"`
   - `customer.subscription.created` / `customer.subscription.updated`:
     - `active` / `trialing` → `billing_status = "active"`, updates `plan`
     - `past_due` → `billing_status = "past_due"` (keeps current `plan`)
     - `unpaid` → `billing_status = "past_due"`, `plan = "free"` (reactivates if paid)
     - `canceled` / `incomplete_expired` → `billing_status = "cancelled"`, `plan = "free"`
   - `customer.subscription.deleted` → `billing_status = "cancelled"`, `plan = "free"`
   - `invoice.payment_failed` → `billing_status = "past_due"`
4. **Entitlement enforcement**: every authenticated `/v1/*` route **except** `/v1/auth/*`, `/v1/billing/*`, `/v1/media/*`, and public health probes (`/health`, `/ready`, `/llms.txt`) returns HTTP `402 Payment Required` when `tenant.billing_status != "active"`:

```json
{
  "detail": {
    "code": "payment_required",
    "message": "an active subscription is required (status: pending_payment)",
    "billing_status": "pending_payment",
    "pricing_url": "https://aividio.com/pricing"
  }
}
```

Existing tenants created by server operators (`video-studio create-tenant`) default to `billing_status = "active"` so operator-provisioned API keys continue working unchanged.

## Environment Variables

Configure Stripe in **TEST mode** (`sk_test_...`) for development and staging. Never hard-code prices or commit real secrets.

| Variable | Default | Description |
|---|---|---|
| `VS_STRIPE_SECRET_KEY` | *(empty — billing off)* | Stripe secret key (`sk_test_...` in test/dev, `sk_live_...` in production). |
| `VS_STRIPE_WEBHOOK_SECRET` | *(empty)* | Stripe webhook endpoint signing secret (`whsec_...`). Required in production when `VS_STRIPE_SECRET_KEY` is set. |
| `VS_STRIPE_PRICE_PRO` | *(empty)* | Explicit Stripe Price ID (`price_...`) for the `pro` plan. Overrides `VS_STRIPE_LOOKUP_PRO` when set. |
| `VS_STRIPE_PRICE_BUSINESS` | *(empty)* | Explicit Stripe Price ID (`price_...`) for the `business` plan. Overrides `VS_STRIPE_LOOKUP_BUSINESS` when set. |
| `VS_STRIPE_LOOKUP_PRO` | `vs_pro_monthly` | Stripe Price `lookup_key` resolved via `GET /v1/prices` when `VS_STRIPE_PRICE_PRO` is unset. |
| `VS_STRIPE_LOOKUP_BUSINESS` | `vs_business_monthly` | Stripe Price `lookup_key` resolved via `GET /v1/prices` when `VS_STRIPE_PRICE_BUSINESS` is unset. |
| `VS_STRIPE_PLANS_JSON` | *(empty)* | Optional JSON array customizing plan display labels/price copy shown on `/pricing` (e.g. `[{"id":"pro","name":"Pro","price_display":"$29","interval":"month","description":"For solo creators"}]`). |
| `VS_BILLING_SUCCESS_URL` | derived from `VS_PUBLIC_BASE_URL` | Default Stripe Checkout / Portal return URL when no relative `success_path` is passed. |
| `VS_BILLING_CANCEL_URL` | derived from `VS_PUBLIC_BASE_URL` | Default Stripe Checkout cancel URL when no relative `cancel_path` is passed. |
| `VS_AUTH_SESSION_TTL_S` | `604800` (7 days) | Lifetime in seconds for `vs_session` browser cookies. |
| `VS_AUTH_TOKEN_TTL_S` | `86400` (24 hours) | Lifetime in seconds for email verification tokens (password reset tokens are capped at 1 hour). |
| `VS_AUTH_EMAIL_FROM` | *(empty)* | Optional `From` address for transactional verification and password-reset emails. |
| `VS_RESEND_API_KEY` | *(empty)* | Optional Resend API key. When blank (default in dev/test), verification and reset links are logged at `INFO`. |

## Auth & Billing Endpoints

- `POST /v1/auth/signup` — create account + `pending_payment` tenant; sets `vs_session` cookie; optional `mint_api_key: true`.
- `POST /v1/auth/login` — email + password login; sets `vs_session` cookie; optional `mint_api_key: true`.
- `POST /v1/auth/logout` — revoke session and clear `vs_session` cookie.
- `POST /v1/auth/verify-email` — consume email verification token.
- `POST /v1/auth/password-reset/request` — issue single-use password reset token (always returns 200 to prevent email enumeration).
- `POST /v1/auth/password-reset/confirm` — set new password and revoke all existing sessions.
- `GET /v1/auth/me` — authenticated account and billing status (exempt from 402).
- `GET /v1/billing/plans` — public catalog of configured subscription plans and quota limits.
- `GET /v1/billing/status` — authenticated plan, `billing_status`, `active`, limits, and usage (exempt from 402).
- `POST /v1/billing/checkout` — start a Stripe Checkout session (`{"plan": "pro" | "business"}`, optional relative `success_path`/`cancel_path`).
- `POST /v1/billing/portal` — start a Stripe Billing Portal session.
- `POST /v1/billing/webhook` — signed Stripe webhook receiver.

## Web Routes

- `/signup` — create account, then redirect to `/pricing`.
- `/login` — sign in with email & password (or switch to the API key tab for agents/CLI keys), plus password reset request.
- `/pricing` — displays configured plans from `GET /v1/billing/plans` and launches Stripe Checkout.
- `/billing/success` — confirms activation via `GET /api/billing/status` and links into the studio (`/`).
- `/billing/cancel` — informs the user no charge was made and links back to `/pricing`.
- Protected `(app)` routes are gated in `web/proxy.ts`: unauthenticated visitors redirect to `/login`; authenticated but unpaid users (`active === false`) redirect to `/pricing`.

## CLI Usage

```bash
video-studio signup --url https://aividio.com --email you@example.com --password-stdin --yes
video-studio login --url https://aividio.com --email you@example.com --password-stdin --yes
video-studio account --json
video-studio billing plans --url https://aividio.com --json
video-studio billing status --json
video-studio billing checkout --plan pro --json
video-studio billing portal --json
video-studio logout --yes --json
```
