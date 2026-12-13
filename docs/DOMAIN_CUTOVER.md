# Domain Cutover Runbook: `studio.medicalrxlab.com` -> `studio.aividio.com`

This document is the operator runbook for migrating the hosted Video Studio / AIVIDIO deployment on `HetznerVS`
(`167.233.172.188`, Hetzner CAX21, `/opt/video-studio`) from `https://studio.medicalrxlab.com` to
`https://studio.aividio.com`, while keeping `https://studio.medicalrxlab.com` alive as a **301 Moved Permanently**
redirect so existing links and API clients continue working during the transition.

> **Safety notice:** Repo changes alone do **not** modify DNS, TLS certificates, or the production VPS. This runbook is
> **DRY-RUN by default**. Phase 0 is read-only or validates staged copies. Phases 1–6 are **LIVE**: every step that
> changes state is marked **[WRITE — owner approval required]** and must not be run until the owner has approved the
> cutover in writing for that step. Anything not marked **[WRITE]** is read-only.

---

## 1. Host & Origin Architecture

| Hostname | Role | Target | Notes |
|---|---|---|---|
| `studio.aividio.com` | **Primary Studio web UI + API** | `167.233.172.188` (`HetznerVS`) | Canonical `VS_PUBLIC_BASE_URL` (`https://studio.aividio.com`). Serves dashboard (`:3100`) and API (`/v1/`, `/health`, `/ready`, `/llms.txt` -> `:8080`). |
| `studio.medicalrxlab.com` | **Legacy redirect host** | `167.233.172.188` (`HetznerVS`) | Kept in DNS and nginx with a valid TLS cert; answers `301 Moved Permanently` -> `https://studio.aividio.com$request_uri`. |
| `aividio.com` (apex) | **Web / marketing apex** (if hosted on `HetznerVS`, else external host) | `167.233.172.188` (or external static/Vercel/CF Pages IP/CNAME) | See [DNS Records](#2-exact-dns-records) for both topologies (same box vs. separate marketing host). |
| `www.aividio.com` | **Alias for apex** | `CNAME` -> `aividio.com` | Redirects to `https://aividio.com` or `https://studio.aividio.com` depending on apex hosting choice. |
| `fish-preview.aividio.com` | **Optional local dev preview tunnel** | Cloudflare Tunnel `filmfusion-fish-preview` | Replaces `fish-preview.medicalrxlab.com` for local Fish Audio voice-agent testing (`docs/FISH_WHATSAPP_AGENT.md`). |

---

## 2. Exact DNS Records

Manage the `aividio.com` zone in Cloudflare DNS. **Keep Cloudflare proxy OFF (`DNS only` / grey cloud)** for
`studio.aividio.com` (matching the existing `deploy/server/README.md` setup) so:
- large multipart uploads up to `520m` (`/v1/studio/`, `/v1/assets`) are not rejected by Cloudflare's 100 MB Free/Pro body limit,
- `certbot --nginx` HTTP-01 challenges terminate directly on `HetznerVS`, and
- real client IPs reach nginx and fail2ban directly.

### 2.1 Primary Studio Host (`aividio.com` zone)

| Type | Name | Content / Target | Proxy | TTL | Purpose |
|---|---|---|---|---|---|
| `A` | `studio` (`studio.aividio.com`) | `167.233.172.188` | **DNS only** (grey) | `300` (raise to `Auto` after cutover) | Primary API + Studio dashboard on `HetznerVS` |
| `AAAA` | `studio` (`studio.aividio.com`) | *(omit unless IPv6 is enabled and verified on `HetznerVS`)* | DNS only | `300` | Only add if `ip -6 addr` on `HetznerVS` shows a public IPv6 and `ufw` allows v6 80/443 |

### 2.2 Apex `aividio.com` and `www.aividio.com`

Choose **Option A** if the Studio web app itself serves the apex, or **Option B** if the apex hosts a separate marketing site:

**Option A — Apex `aividio.com` served by `HetznerVS`:**

| Type | Name | Content / Target | Proxy | TTL | Purpose |
|---|---|---|---|---|---|
| `A` | `@` (`aividio.com`) | `167.233.172.188` | **DNS only** (grey) | `300` | Apex web app on `HetznerVS` |
| `CNAME` | `www` (`www.aividio.com`) | `aividio.com` | **DNS only** (grey) | `300` | `www` alias |

**Option B — Apex `aividio.com` hosted separately (e.g., Cloudflare Pages / Vercel):**

| Type | Name | Content / Target | Proxy | TTL | Purpose |
|---|---|---|---|---|---|
| `CNAME` (flattened) / `A` | `@` (`aividio.com`) | *(hosting provider target)* | Provider default | `300` | Marketing site; links CTA / login to `https://studio.aividio.com` |
| `CNAME` | `www` (`www.aividio.com`) | `aividio.com` | Provider default | `300` | `www` alias |

If the browser-facing web UI ever runs on a different origin from `VS_PUBLIC_BASE_URL`, set
`VS_STUDIO_WEB_ORIGIN=https://studio.aividio.com` (or `https://aividio.com`) in `/opt/video-studio/.env`.

### 2.3 Legacy Host (`medicalrxlab.com` zone — keep during cutover!)

| Type | Name | Content / Target | Proxy | TTL | Purpose |
|---|---|---|---|---|---|
| `A` | `studio` (`studio.medicalrxlab.com`) | `167.233.172.188` | **DNS only** (grey) | `300` | **Do NOT delete.** Must stay pointed at `HetznerVS` so TLS handshake + `301` redirect to `https://studio.aividio.com` succeed. |

### 2.4 Transactional / Alert Email DNS (`aividio.com` zone, Resend)

Alertmanager (`VS_ALERT_EMAIL_FROM`) and the Cloudflare uptime Worker (`ALERT_FROM`) send from `studio@aividio.com`
(or `alerts@aividio.com`) via Resend. Before updating `VS_ALERT_EMAIL_FROM` or `deploy/uptime-worker/wrangler.toml`:

1. **[WRITE — owner approval required]** Add `aividio.com` in the Resend dashboard (**Domains -> Add Domain**).
2. **[WRITE — owner approval required]** Create the exact `TXT` (DKIM `resend._domainkey.aividio.com`, SPF on `send.aividio.com`) and `MX` (`send.aividio.com`)
   records Resend generates in the `aividio.com` DNS zone.
3. **[WRITE — owner approval required]** Add a DMARC record if not already present:
   - `TXT` `_dmarc` -> `"v=DMARC1; p=quarantine; rua=mailto:dmarc@aividio.com"`
4. Wait until Resend shows `aividio.com` as **Verified** (read-only check).

---

## 3. TLS Issuance & Renewal (`certbot --nginx`)

Both `studio.aividio.com` and `studio.medicalrxlab.com` must present valid HTTPS certificates on port 443 so browsers
and HTTP clients complete the TLS handshake on the old host before receiving the `301` redirect.

In `deploy/server/nginx-video-studio.conf`, the legacy redirect puts `return 301 https://studio.aividio.com$request_uri;`
inside `location /` (not at the `server` level) specifically so `certbot --nginx` can inject
`location = /.well-known/acme-challenge/...` for HTTP-01 issuance and automatic 60-day renewal without being
short-circuited by the redirect.

### Certificate commands (run on `HetznerVS` during cutover)

**[WRITE — owner approval required]** The `certbot --nginx` commands below issue and install certificates. Only
`certbot renew --dry-run` at the end of this section is read-only.

**Primary + legacy SAN certificate (recommended — one cert to monitor and renew):**
```bash
sudo certbot --nginx \
  --cert-name studio.aividio.com \
  -d studio.aividio.com \
  -d studio.medicalrxlab.com
```

If Option A (apex on `HetznerVS`) is also active:
```bash
sudo certbot --nginx \
  --cert-name studio.aividio.com \
  -d studio.aividio.com \
  -d studio.medicalrxlab.com \
  -d aividio.com \
  -d www.aividio.com
```

Verify auto-renewal without modifying live certificates:
```bash
sudo certbot renew --dry-run
```

---

## 4. Server & External Config Changes

All repo files below have already been updated in git to default to `studio.aividio.com` while preserving the legacy
`studio.medicalrxlab.com` 301 block in `deploy/server/nginx-video-studio.conf`. On the server / external platforms,
apply these changes in order. **Every item below is a [WRITE — owner approval required] change**; the repo edits are
already committed, and applying them to the server or external services is live.

1. **[WRITE — owner approval required] nginx (`/etc/nginx/sites-available/video-studio`)**
   - Install from `deploy/server/nginx-video-studio.conf` with `__DOMAIN__` replaced by `studio.aividio.com`
     (or `studio.aividio.com aividio.com www.aividio.com` for Option A).
   - Confirm the second `server` block (`server_name studio.medicalrxlab.com;`) is present with
     `return 301 https://studio.aividio.com$request_uri;`.
   - Confirm `/etc/nginx/sites-enabled/00-default` (`deploy/server/nginx/vs-default-server.conf`) remains enabled so
     unknown hosts and bare IP requests are dropped (`444` / `ssl_reject_handshake on`).
2. **[WRITE — owner approval required] App environment (`/opt/video-studio/.env`, mode `600`)**
   - Update:
     ```dotenv
     VS_PUBLIC_BASE_URL=https://studio.aividio.com
     VS_ALERT_EMAIL_FROM="Video Studio Alerts <studio@aividio.com>"
     ```
   - Leave `VS_BILLING_SUCCESS_URL` and `VS_BILLING_CANCEL_URL` unset (they automatically derive
     `https://studio.aividio.com/?billing=success` and `https://studio.aividio.com/?billing=cancelled`), or update them
     explicitly if overridden.
   - If `VS_STUDIO_WEB_ORIGIN` is explicitly set, update it to `https://studio.aividio.com` (or `https://aividio.com`).
   - Recreate `api`, `worker`, and `web` containers so they pick up the new `.env` values:
     ```bash
     cd /opt/video-studio
     VS_IMAGE_TAG=$(cat CURRENT_TAG) docker compose -f compose.prod.yaml up -d api worker web
     ```
3. **[WRITE — owner approval required] Server monitoring (`/opt/video-studio/monitoring`)**
   - Copy updated `deploy/server/monitoring/{prometheus.yml,blackbox.yml,rules.yml}` to `/opt/video-studio/monitoring/`.
   - Re-render Alertmanager config from updated `.env`:
     ```bash
     cd /opt/video-studio/monitoring
     sudo ./render-alertmanager.sh
     docker compose -f compose.monitoring.yaml up -d --force-recreate prometheus blackbox-exporter alertmanager
     ```
4. **[WRITE — owner approval required] Cloudflare Uptime Worker (`deploy/uptime-worker`)**
   - Confirm `deploy/uptime-worker/wrangler.toml` has:
     - `TARGET_URL = "https://studio.aividio.com/ready"`
     - `ALERT_FROM = "Video Studio Uptime <studio@aividio.com>"`
   - Deploy from the operator machine:
     ```bash
     cd deploy/uptime-worker && wrangler deploy
     ```
5. **[WRITE — owner approval required] External webhooks & clients**
   - **Stripe** (when billing is active): add/update webhook endpoint to `https://studio.aividio.com/v1/billing/webhook`
     (note: Stripe does **not** follow `301` redirects on webhook `POST`s).
   - **Fish Audio WhatsApp Voice Agent**: re-run `uv run video-studio fish-agent setup --studio-url https://studio.aividio.com --studio-api-key "$VS_API_KEY"` so all 9 webhook tool URLs and inbound/post-call webhooks target `studio.aividio.com`.
   - **CLI / TUI / Mac app**: re-login or update URL to `https://studio.aividio.com` (`video-studio login --url https://studio.aividio.com`).
   - **API `POST` clients**: standard HTTP `301` redirects can cause some clients to rewrite `POST` -> `GET`; notify
     external API consumers to update `VS_API_URL` / base URL before retiring `studio.medicalrxlab.com`.

---

## 5. Step-by-Step DRY-RUN Runbook

Execute **Phase 0** completely before changing any DNS record or touching production files. Phase 0 steps are read-only
or validate staged copies without reloading services, except steps 4 and 5, which write scratch files on the server and
are marked **[WRITE — owner approval required]**. Skip a marked step only if the owner has not approved it; the rest of
Phase 0 can still run.

Legend: **[WRITE — owner approval required]** changes DNS, TLS, nginx, `.env`, containers, monitoring, or server files.
Unmarked steps are read-only checks or dry-runs. Do not run a **[WRITE]** step without a recorded owner approval.

### Phase 0 — Pre-flight & Dry-Run Validation (Zero Production Impact)

1. **Validate local repo configs and tests** (from your workstation):
   ```bash
   export VS_GATE_REMOTE=0
   uv run pytest -q tests/test_domain_aividio.py tests/test_nginx_body_limits.py tests/test_config_production.py tests/test_config_billing_urls.py tests/test_env_example.py
   ```
2. **Validate Prometheus alert rules offline** (from your workstation, requires Docker):
   ```bash
   docker run --rm -v "$PWD/deploy:/w:ro" --entrypoint promtool prom/prometheus:v2.53.0 \
     check rules /w/server/monitoring/rules.yml
   docker run --rm -v "$PWD/deploy:/w:ro" --entrypoint promtool prom/prometheus:v2.53.0 \
     check config /w/server/monitoring/prometheus.yml
   ```
3. **Check current live DNS before making changes**:
   ```bash
   dig +short A studio.medicalrxlab.com
   dig +short A studio.aividio.com
   dig +short A aividio.com
   dig +short CNAME www.aividio.com
   ```
   Expected pre-cutover: `studio.medicalrxlab.com` returns `167.233.172.188`.
4. **[WRITE — owner approval required] Snapshot current production nginx & `.env` (backup copy on `HetznerVS`)**:
   ```bash
   ssh HetznerVS 'sudo mkdir -p /root/domain-cutover-backup && \
     sudo cp -a /etc/nginx/sites-available/video-studio /root/domain-cutover-backup/nginx-video-studio.bak && \
     sudo cp -a /opt/video-studio/.env /root/domain-cutover-backup/.env.bak && \
     sudo chmod 600 /root/domain-cutover-backup/.env.bak && \
     sudo cp -a /opt/video-studio/monitoring /root/domain-cutover-backup/monitoring.bak'
   ```
5. **[WRITE — owner approval required] Stage and syntax-test the new nginx config WITHOUT enabling or reloading it** (writes `/tmp` files on `HetznerVS`):
   ```bash
   sed 's/__DOMAIN__/studio.aividio.com/g' deploy/server/nginx-video-studio.conf \
     | ssh HetznerVS 'sudo tee /tmp/video-studio-aividio.conf >/dev/null'
   ssh HetznerVS 'sudo nginx -t'   # confirm current live config is clean before edits
   ```
   To dry-run the staged config in isolation (without replacing `/etc/nginx/sites-available/video-studio`):
   ```bash
   ssh HetznerVS 'sudo sh -c "cp /etc/nginx/nginx.conf /tmp/nginx-dryrun.conf && \
     sed -i \"s|/etc/nginx/sites-enabled/\*|/tmp/video-studio-aividio.conf|\" /tmp/nginx-dryrun.conf && \
     nginx -t -c /tmp/nginx-dryrun.conf && \
     rm -f /tmp/nginx-dryrun.conf"'
   ```
6. **Dry-run Certbot issuance against Let's Encrypt staging CA** (once DNS `A studio.aividio.com -> 167.233.172.188` has propagated, BEFORE switching live traffic):
   ```bash
   ssh HetznerVS 'sudo certbot certonly --staging --dry-run --nginx \
     -d studio.aividio.com -d studio.medicalrxlab.com'
   ```
7. **Dry-run Cloudflare Uptime Worker deploy**:
   ```bash
   cd deploy/uptime-worker && wrangler deploy --dry-run
   ```

---

### Phase 1 — DNS & Email Verification

**Gate:** owner approval required before steps 1–2. Steps 3–5 are read-only.

1. **[WRITE — owner approval required]** Create the `A` record `studio.aividio.com -> 167.233.172.188` (Cloudflare **DNS only**, TTL `300`).
2. **[WRITE — owner approval required]** Create apex `aividio.com` and `www.aividio.com` records per Option A or Option B above.
3. Verify `studio.medicalrxlab.com` still resolves to `167.233.172.188` (do **not** remove it).
4. Verify propagation from two public resolvers:
   ```bash
   dig @1.1.1.1 +short A studio.aividio.com
   dig @8.8.8.8 +short A studio.aividio.com
   ```
   Both must return `167.233.172.188`.
5. Confirm `aividio.com` is **Verified** in Resend (read-only check).

---

### Phase 2 — Reverse Proxy, TLS, and Application Cutover

**Gate:** owner approval required before every step below. Do not start Phase 2 until Phase 1 is verified.

1. **[WRITE — owner approval required]** Install the staged nginx config and validate:
   ```bash
   ssh HetznerVS 'sudo cp /tmp/video-studio-aividio.conf /etc/nginx/sites-available/video-studio && \
     sudo rm -f /tmp/video-studio-aividio.conf && \
     sudo nginx -t && sudo systemctl reload nginx'
   ```
2. **[WRITE — owner approval required]** Issue the production Let's Encrypt TLS certificate covering both hosts (the
   `certbot renew --dry-run` in the same block is read-only):
   ```bash
   ssh HetznerVS 'sudo certbot --nginx --cert-name studio.aividio.com \
     -d studio.aividio.com -d studio.medicalrxlab.com'
   ssh HetznerVS 'sudo nginx -t && sudo systemctl reload nginx && sudo certbot renew --dry-run'
   ```
3. **[WRITE — owner approval required]** Update `/opt/video-studio/.env` (`VS_PUBLIC_BASE_URL=https://studio.aividio.com` and
   `VS_ALERT_EMAIL_FROM="Video Studio Alerts <studio@aividio.com>"`) and recreate app containers:
   ```bash
   ssh HetznerVS 'cd /opt/video-studio && \
     VS_IMAGE_TAG=$(cat CURRENT_TAG) docker compose -f compose.prod.yaml up -d api worker web'
   ```

---

### Phase 3 — Monitoring, Uptime Worker, and Integrations

**Gate:** owner approval required before every step below.

1. **[WRITE — owner approval required]** Copy monitoring configs and reload monitoring stack:
   ```bash
   scp deploy/server/monitoring/prometheus.yml \
       deploy/server/monitoring/blackbox.yml \
       deploy/server/monitoring/rules.yml \
       HetznerVS:/opt/video-studio/monitoring/
   ssh HetznerVS 'cd /opt/video-studio/monitoring && \
     sudo ./render-alertmanager.sh && \
     docker compose -f compose.monitoring.yaml up -d --force-recreate prometheus blackbox-exporter alertmanager'
   ```
2. **[WRITE — owner approval required]** Deploy Cloudflare Uptime Worker (run `wrangler deploy --dry-run` from Phase 0 first):
   ```bash
   cd deploy/uptime-worker && wrangler deploy
   ```
3. **[WRITE — owner approval required]** Update external webhooks (Stripe webhook URL, Fish Audio agent via `video-studio fish-agent setup`).

---

### Phase 4 — Post-Cutover Verification Checklist

All checks in this phase are **read-only** (`curl`, `openssl`, Prometheus UI). Run them after the Phase 2–3 writes
have been approved and executed:

```bash
# 1. Primary API readiness & version
curl -fsS https://studio.aividio.com/ready | jq .
# Expect: {"status":"ok","database":"ok","redis":"ok","storage":"ok","config":"ok"}

# 2. Primary dashboard logged-out redirect (must be 307 -> https://studio.aividio.com/login)
curl -sI https://studio.aividio.com/ | grep -iE '^(http/|location:)'

# 3. Public llms.txt advertises new origin
curl -fsS https://studio.aividio.com/llms.txt | head -n 6
# Expect: "Base URL: https://studio.aividio.com"

# 4. OpenAPI schema lists https://studio.aividio.com
curl -fsS https://studio.aividio.com/openapi.json | jq '.servers'

# 5. Legacy host returns 301 preserving path and query string (both HTTPS and HTTP)
curl -sI "https://studio.medicalrxlab.com/ready?check=1" | grep -iE '^(http/|location:)'
# Expect: HTTP/2 301  and  location: https://studio.aividio.com/ready?check=1

curl -sI "http://studio.medicalrxlab.com/login" | grep -iE '^(http/|location:)'
# Expect: HTTP/1.1 301  and  location: https://studio.aividio.com/login

# 6. TLS certificate covers both SANs and validates cleanly
openssl s_client -connect studio.aividio.com:443 -servername studio.aividio.com </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -dates -ext subjectAltName
openssl s_client -connect studio.medicalrxlab.com:443 -servername studio.medicalrxlab.com </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -dates -ext subjectAltName

# 7. External uptime Worker status
curl -fsS https://video-studio-uptime.connorodea.workers.dev/status | jq .
```

Also verify Prometheus via SSH tunnel (`ssh -L 9090:localhost:9090 HetznerVS` -> `http://localhost:9090/alerts`):
only `Watchdog` should be firing, and all `blackbox` + `blackbox-redirect` targets for `studio.aividio.com` must be `UP`.

---

### Phase 5 — Rollback Procedure

**[WRITE — owner approval required]** Rollback changes live nginx, `.env`, containers and monitoring. Do not run it
without the owner's approval, except that the owner may pre-authorise it as an abort rule in the change ticket.

If any verification check fails after Phase 2:

```bash
ssh HetznerVS 'sudo cp -a /root/domain-cutover-backup/nginx-video-studio.bak /etc/nginx/sites-available/video-studio && \
  sudo nginx -t && sudo systemctl reload nginx && \
  sudo cp -a /root/domain-cutover-backup/.env.bak /opt/video-studio/.env && \
  cd /opt/video-studio && VS_IMAGE_TAG=$(cat CURRENT_TAG) docker compose -f compose.prod.yaml up -d api worker web && \
  sudo cp -a /root/domain-cutover-backup/monitoring.bak/{prometheus.yml,blackbox.yml,rules.yml} /opt/video-studio/monitoring/ && \
  cd /opt/video-studio/monitoring && sudo ./render-alertmanager.sh && \
  docker compose -f compose.monitoring.yaml up -d --force-recreate prometheus blackbox-exporter alertmanager'
```

Because `studio.medicalrxlab.com` DNS was never removed, rollback restores previous live behavior within ~30 seconds.

---

### Phase 6 — Retiring `studio.medicalrxlab.com` (After Soak Window)

Keep the `studio.medicalrxlab.com` 301 redirect and DNS record active for at least **30–90 days**. Before retiring it:
1. Inspect nginx access logs for remaining traffic to the old host (read-only):
   ```bash
   ssh HetznerVS 'grep -c "studio.medicalrxlab.com" /var/log/nginx/video-studio.access.log || true'
   ```
2. **[WRITE — owner approval required]** Once residual traffic is zero (or only bots), remove the legacy `server` block from
   `/etc/nginx/sites-available/video-studio`, reissue the cert with `-d studio.aividio.com` only, reload nginx, and
   delete the `studio.medicalrxlab.com` DNS record.
