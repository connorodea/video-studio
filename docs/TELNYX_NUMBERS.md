# Phone numbers for SMS verification codes (Telnyx)

Video Studio can keep a register of phone numbers (number -> channel label) and show the SMS code that a platform
sends to a number. A person does each account signup and types the code. Nothing here fills in, submits or automates
a signup or verification form on any platform, and nothing here drives a browser.

Researched 2026-11-11 from the Telnyx developer docs and OpenAPI spec. No Telnyx account was used and no call was
made to Telnyx, so nothing below is tested against the live service.

## Read this first: what is not confirmed

| Question | Answer |
|---|---|
| Can a Telnyx eSIM receive SMS codes? | **Unconfirmed; today no.** The docs mark SMS on SIM numbers "coming soon". A SIM gets a number only when voice (beta) is enabled. |
| Which product receives SMS today? | A long-code number on a messaging profile with a webhook (`message.received`). This is what the code uses. |
| Do Google or YouTube codes arrive on a Telnyx long code? | **Not confirmed.** No Telnyx page says that short-code SMS arrives, and platforms often refuse numbers that a carrier lookup classes as VoIP. |
| Is 10DLC registration necessary to receive only? | **Not confirmed.** The docs require it to send; they do not address receive-only use. |

Test with one number (about 1.10 USD for a month) before you order more. If the code does not arrive, this feature
does not help for that platform.

## How it works

```
platform ──SMS──> Telnyx number ──message.received (Ed25519 signed)──> POST /v1/telnyx/webhooks/messaging
                                                                           │ signature checked on the raw bytes
                                                                           │ number in the register? else ignored
                                                                           ▼
                                                               inbound_sms (body sealed per tenant)
you ── video-studio numbers code +1... ──> GET /v1/numbers/{number}/code ──> ••••16  (--reveal: 481516)
```

- One Telnyx account serves the whole deployment. Only the tenant in `VS_TELNYX_TENANT_ID` can bind a number or
  read a code; every other tenant gets `404`.
- A number is the primary key of the register, so it belongs to one tenant only.
- The SMS body is stored sealed (AES-256-GCM, tenant id as associated data, key from `VS_SIGNING_SECRET`).
- A server-side failure in the webhook is answered with `503` and never raised, so the SMS text cannot reach an
  error tracker through stack variables. Sentry events already carry no request body (`telemetry.scrub`).
- Logs hold the last four digits of a number and at most the last two digits of a code. They never hold the API
  key or an SMS body.
- A stored SMS is deleted when a newer one arrives for the same number after `VS_TELNYX_MESSAGE_TTL_S` (one day).
- No API route and no CLI command orders a number or an eSIM. Ordering spends money and is a deliberate step in
  Python (below).

## Settings

| Variable | Meaning |
|---|---|
| `VS_TELNYX_API_KEY` | Telnyx API key (portal.telnyx.com, API Keys). Needed to list and bind numbers. |
| `VS_TELNYX_PUBLIC_KEY` | Base64 Ed25519 public key (Mission Control, Keys & Credentials, Public Key). With no key the webhook refuses every call. |
| `VS_TELNYX_TENANT_ID` | The one tenant id that may use the numbers. Empty: the feature is off. |
| `VS_TELNYX_WEBHOOK_TOLERANCE_S` | Allowed clock difference for a webhook, default `300` (Telnyx recommends 5 minutes). |
| `VS_TELNYX_MESSAGE_TTL_S` | How long an SMS is kept after a newer one arrives, default `86400`. |

## Set up (each step is yours; steps 2 and 3 spend money)

1. Put the three settings above in `.env` and restart the API. Run the migration: `alembic upgrade head`.
2. Make a messaging profile whose webhook is this API. The URL must be public and `https`:

   ```python
   from video_studio.config import get_settings
   from video_studio.providers.telnyx_numbers import TelnyxNumbers

   t = TelnyxNumbers(get_settings().telnyx_api_key)
   profile = t.create_messaging_profile("vs-codes", "https://<your API host>/v1/telnyx/webhooks/messaging")
   ```

   Leave message redaction off on the profile, or the webhook holds no text.
3. Find and order one number on that profile:

   ```python
   found = t.search_available(country_code="US", limit=3)  # no charge
   order = t.order_numbers([found[0]["phone_number"]], messaging_profile_id=profile["id"])  # SPENDS MONEY
   ```

4. Bind the number to a channel label and check the register:

   ```bash
   video-studio numbers list --account                  # every number the Telnyx account owns
   video-studio numbers assign +13125550001 "Operator Daily"
   video-studio numbers list                            # the register
   ```

5. Do the signup yourself in a browser. When the platform sends the SMS:

   ```bash
   video-studio numbers code +13125550001               # ••••16, masked
   video-studio numbers code +13125550001 --reveal      # 481516; the server records the reveal
   ```

   Type the code into the page yourself.

If the API is not on a public address, the edge relay in `deploy/telnyx-edge-relay` (PR #236) can forward the webhook:
add `/v1/telnyx/webhooks/messaging` to its `ALLOWED_PATHS`. It forwards the body byte for byte and keeps the
`telnyx-*` headers, which the signature check needs.

## Channels

Use the official paths. One Google account can own several YouTube channels, and uploads go through the YouTube Data
API (`docs/CHANNELS.md`, `docs/PUBLICATIONS.md`). The channel label here is a free text name; it is not linked to a
channel profile.

## Telnyx endpoints used by the client

`src/video_studio/providers/telnyx_numbers.py`. Each path is in the Telnyx docs or OpenAPI spec.

| Method | Telnyx path | Client method | Charge |
|---|---|---|---|
| GET | `/v2/available_phone_numbers` | `search_available` | no |
| POST | `/v2/number_orders` | `order_numbers` | **yes** |
| GET | `/v2/phone_numbers` | `list_numbers` | no |
| POST | `/v2/messaging_profiles` | `create_messaging_profile` | no |
| PATCH | `/v2/phone_numbers/{id}/messaging` | `set_messaging_profile` | no |
| GET | `/v2/messages/{id}` | `get_message` (kept 10 days; no confirmed endpoint lists inbound messages with their text) | no |
| POST | `/v2/actions/purchase/esims` | `purchase_esims` | **yes** |
| GET | `/v2/sim_cards` | `list_sim_cards` | no |
| POST | `/v2/sim_cards/{id}/actions/enable` | `enable_sim_card` | monthly charge while active |
| GET | `/v2/sim_cards/{id}/activation_code` | `esim_activation_code` | no |
| GET | `/v2/mobile_phone_numbers` | `list_mobile_numbers` | no |

The eSIM methods are present because the endpoints are documented. They do not give a number that receives SMS today.
If Telnyx releases SMS on SIM numbers with the same `message.received` webhook, the register and the code route work
for those numbers too; `numbers assign` then also needs to accept a number from `/v2/mobile_phone_numbers`.

## Webhook signature

Telnyx signs the bytes `{telnyx-timestamp}|{raw body}` with Ed25519 and sends the base64 signature in
`telnyx-signature-ed25519`. The API checks the raw bytes (never re-serialized JSON), refuses a timestamp more than
`VS_TELNYX_WEBHOOK_TOLERANCE_S` away in either direction, and refuses every call when no public key is set. Telnyx
waits 2 seconds for an answer and retries, so the handler makes no call to Telnyx and ignores a message id it has
already stored.

## Cost (Telnyx pricing pages, read 2026-11-11)

| Item | Price |
|---|---|
| Local number | from 1.00 USD per month, + 0.10 USD per month for SMS |
| Inbound SMS | 0.004 USD per message part + carrier fee (T-Mobile 0.0025 USD; Verizon none) |
| eSIM | 0.70 USD once + 2.00 USD per active SIM per month + data |
| Mobile Voice on a SIM | 5.00 USD per SIM per month |

## Tests

`tests/test_telnyx_numbers.py`, `tests/test_numbers_api.py`, `tests/test_cli_numbers.py`. Telnyx is mocked in every
test.
