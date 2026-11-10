# AIVIDIO Grow — AI CMO & Specialist Marketing Agents Design Spec (`UPS-689`)

- **Status**: Design specification (no runtime routes mounted yet; see [Section 10](#10-first-three-vertical-slices--acceptance-tests) for phased delivery)
- **Linear**: `UPS-689`
- **Subsystem**: `src/video_studio/grow/` (domain, crawler, CMO orchestrator, specialist workers, policy & SEO gates, connectors, metrics) + `src/video_studio/grow_api.py`
- **Related Code & Specs**:
  - Agent runtime, budgets, schedules, outcomes & tools: `src/video_studio/agent/runner.py`, `src/video_studio/agent/budget.py`, `src/video_studio/agent/costs.py`, `src/video_studio/agent/schedules.py`, `src/video_studio/agent/outcomes.py`, `src/video_studio/agent/grader.py`, `src/video_studio/agent/tools.py`, `docs/AGENT.md`, `docs/agent/AGENT-CONTROL-DESIGN.md`, `docs/agent/EDIT-SURFACE.md`
  - Model configuration baseline (`src/video_studio/config.py:59,74-77,91-95`): existing `openrouter_model: str = "z-ai/glm-5.3"` (`:59`), `director_writer_model: str = "anthropic/claude-sonnet-5"` (`:74`), `director_judge_model: str = "anthropic/claude-sonnet-5"` (`:75`), `director_vision_model: str = "google/gemini-3.8-flash"` (`:76`), `director_cheap_model: str = "anthropic/claude-haiku-5.5"` (`:77`), and `agent_model: str = "claude-haiku-5-5"` (`:91`); plus new `grow_orchestrator_model: str = "z-ai/glm-5.3"` and `grow_specialist_model: str = "anthropic/claude-haiku-5.5"` added by Grow
  - Video production & staged quality gates: `src/video_studio/director/runner.py`, `src/video_studio/director/plan.py`, `src/video_studio/director/llm.py`, `src/video_studio/director/media.py`, `src/video_studio/director/models.py`, `src/video_studio/pipeline.py`, `src/video_studio/draft_api.py`
  - Evidence retrieval, polite HTTP caching & claim/number guardrails: `src/video_studio/research/__init__.py`, `src/video_studio/research/http.py`, `src/video_studio/research/factsheet.py`, `src/video_studio/research/rules.py`, `src/video_studio/research/sources.py`, `src/video_studio/research/script.py`, `src/video_studio/metadata.py`
  - Channel profiles, credentials, disclosures & durable publication state machine: `src/video_studio/channels.py`, `src/video_studio/channel_api.py`, `src/video_studio/publications.py`, `src/video_studio/publication_api.py`, `src/video_studio/youtube.py`, `docs/CHANNELS.md`, `docs/PUBLICATIONS.md`
  - Network SSRF guard, tenant secret encryption, billing, quotas & observability: `src/video_studio/providers/netguard.py`, `src/video_studio/tenant_secrets.py`, `src/video_studio/billing.py`, `src/video_studio/quotas.py`, `src/video_studio/ratelimit.py`, `src/video_studio/observability.py`, `src/video_studio/llms.py`, `src/video_studio/experiments.py`, `src/video_studio/recommend.py`
  - System map: `docs/ARCHITECTURE.md`, `docs/THREAT_MODEL.md`, `docs/OPERATIONS.md`, `docs/DECISIONS.md`

---

## Overview & Design Goals

**AIVIDIO Grow** extends AIVIDIO from an on-demand video studio into a tenant-scoped, human-gated autonomous marketing engine. Starting from a single website URL — optionally enriched with per-tenant read-only Google Search Console (GSC) and Google Analytics 4 (GA4) OAuth connections — Grow crawls the tenant's public site, builds a grounded first-party fact sheet, generates a concrete 30-day growth plan, and prepares a daily slate of ready-to-review deliverables across technical SEO, AI-search citation readiness, long-form articles, X posts/threads, LinkedIn posts, draft-only Reddit replies, and short-form creator/UGC videos rendered as native FilmFusion (`video_studio`) jobs.

Grow enforces four non-negotiable architectural invariants inherited from the existing `video_studio` codebase:

1. **Human approval gates every external action**: Scheduled runs draft, lint, fact-check, and queue work items into `needs_approval`. Nothing is published, scheduled externally, or pushed to a third-party platform until a human explicitly approves the exact `content_version` and `content_sha256` they inspected (mirroring `publications.approve` in `src/video_studio/publications.py:259-275`). Reddit items are strictly draft-only and **never** auto-post even after approval.
2. **One top-level planner, cheap bounded specialists**: Only the top-level CMO Orchestrator uses `z-ai/glm-5.3` (via new setting `grow_orchestrator_model: str = "z-ai/glm-5.3"`, matching existing `openrouter_model: str = "z-ai/glm-5.3"` in `src/video_studio/config.py:59`). Every specialist agent runs on `anthropic/claude-haiku-5.5` (via new setting `grow_specialist_model: str = "anthropic/claude-haiku-5.5"`, matching existing `director_cheap_model: str = "anthropic/claude-haiku-5.5"` in `src/video_studio/config.py:77` and `agent_model: str = "claude-haiku-5-5"` in `src/video_studio/config.py:91`) inside fixed token, step, time, and microdollar reservations serialized under the shared Postgres advisory lock `_LOCK_KEY = 0x5653_4147` (`src/video_studio/agent/budget.py:23`), with zero silent escalation to costlier models.
3. **First-party grounding, zero fabricated claims or metrics**: Every number, product claim, and internal link in generated copy is checked deterministically against the tenant's crawled `SiteFactSheet` (or `FactSheet` from `src/video_studio/research/` for medical topics, reusing `numbers_in` / `claim_numbers` in `src/video_studio/research/rules.py:109-118` and `check_llm_metadata` in `src/video_studio/metadata.py:153-180`). Outcome reports and confidence levels come strictly from the tenant's own GSC, GA4, YouTube, and queue telemetry — never fixed constants or synthetic projections (matching `src/video_studio/recommend.py:15-25`, where absence of statistically significant evidence returns `CONFIDENCE_NONE = "none"` and `REASON_NO_EVIDENCE = "no significant experiments yet"`, and `src/video_studio/experiments.py:18`, which returns `REASON_INSUFFICIENT = "not enough data"`).
4. **CLI + REST + MCP first, GraphQL second, Web Dashboard third**: Every workflow runs end-to-end from `video-studio grow` (`src/video_studio/cli.py`), `/v1/grow/*` (`src/video_studio/api.py`), and `video-studio-mcp` (`src/video_studio/mcp_server.py`) through the single `/v1` API gateway before GraphQL resolvers or Next.js dashboard screens are built on top.

---

## 1. Agent Topology: CMO Orchestrator (`GLM 5.3`) & Specialist Agents (`Haiku 5.5`)

```
  Site Crawl (robots.txt + netguard)     GSC + GA4 (read-only OAuth, tenant_secrets)
                 │                                        │
                 └───────────────────┬────────────────────┘
                                     ▼
                    SiteSnapshot + SiteFactSheet + MetricDeltas
                    (+ AgentNote memory + ChannelProfile config)
                                     │
                                     ▼
        ┌────────────────────────────────────────────────────────────┐
        │         CMO Orchestrator (`z-ai/glm-5.3`, UPS-686)         │
        │  1 call per 30-day plan or morning pass -> typed JSON plan │
        │  Assigns bounded briefs, target URLs, queries & pillars    │
        └────────────────────────────┬───────────────────────────────┘
                                     │ fan-out (Celery / bounded worker steps)
       ┌───────────┬───────────┬─────┴─────┬───────────┬───────────┬───────────┐
       ▼           ▼           ▼           ▼           ▼           ▼           ▼
  site_auditor ai_citation  article     x_writer   linkedin    reddit_     ugc_video
   (Haiku 5.5) (Haiku 5.5)  _writer    (Haiku 5.5)  _writer    drafter    (Haiku 5.5)
                            (Haiku)                 (Haiku)   (Haiku 5.5)      │
       │           │           │           │           │           │           ▼
       │           │           │           │           │           │    Draft / FilmFusion
       │           │           │           │           │           │     Job (`jobs.py`,
       │           │           │           │           │           │    `director/`, TTS)
       └───────────┴───────────┴─────┬─────┴───────────┴───────────┴───────────┘
                                     ▼
               Deterministic Gates (SEO, policy, numbers, disclosures)
                                     │
                                     ▼
                    Daily Approval Queue (`grow_work_items`)
             draft -> needs_approval -> [Human Review] -> approved ...
```

### 1.1 Model Routing Contract

Current `src/video_studio/config.py:59,74-77,91-95` defines the repository's model baseline:

```python
openrouter_model: str = "z-ai/glm-5.3"  # src/video_studio/config.py:59
director_writer_model: str = "anthropic/claude-sonnet-5"  # src/video_studio/config.py:74
director_judge_model: str = "anthropic/claude-sonnet-5"  # src/video_studio/config.py:75
director_vision_model: str = "google/gemini-3.8-flash"  # src/video_studio/config.py:76
director_cheap_model: str = "anthropic/claude-haiku-5.5"  # src/video_studio/config.py:77
agent_model: str = "claude-haiku-5-5"  # src/video_studio/config.py:91
agent_priced_model: str = "claude-haiku-5-5"  # src/video_studio/config.py:92
```

Grow adds dedicated `grow_*` settings to `Settings` in `src/video_studio/config.py` (in Vertical Slice 1) that align with these exact defaults while keeping Grow's planner and worker roles independently configurable and explicitly priced:

| Role | Setting (`src/video_studio/config.py`) | Default Model | Invocations | Purpose |
|---|---|---|---|---|
| **CMO Orchestrator** | New `grow_orchestrator_model` (`VS_GROW_ORCHESTRATOR_MODEL`; matches existing `openrouter_model: str = "z-ai/glm-5.3"` at `src/video_studio/config.py:59`) | `z-ai/glm-5.3` | 1 call per 30-day plan; 1 call per daily morning slate | Reads compact `SiteSnapshot` summary, GSC/GA4 opportunity deltas, tenant `AgentNote` preferences, prior item approvals/rejections, and emits a strict Pydantic `GrowthPlanSpec` or `DailySlateSpec` (`ConfigDict(extra="forbid")`). |
| **Specialist Workers** | New `grow_specialist_model` (`VS_GROW_SPECIALIST_MODEL`; matches existing `director_cheap_model: str = "anthropic/claude-haiku-5.5"` at `src/video_studio/config.py:77` and `agent_model: str = "claude-haiku-5-5"` at `src/video_studio/config.py:91`) | `anthropic/claude-haiku-5.5` (`claude-haiku-5-5` on direct Anthropic) | 1–2 calls per work item (draft + at most 1 gate-feedback repair, mirroring `STAGES` in `src/video_studio/director/runner.py:56-74`) | Executes a single narrow brief with deterministic Python pre- and post-checks. Never plans across channels or modifies its own brief. |
| **Vision QA (UGC Video only)** | Existing `director_vision_model` (`src/video_studio/config.py:76`) | `google/gemini-3.8-flash` | Reused unchanged inside `src/video_studio/director/runner.py:66,127` (`"vision": settings.director_vision_model`) & `src/video_studio/director/media.py:680` | Checks rendered keyframes when a UGC video runs through `VS_PIPELINE=director`. |

Every model call reserves its worst-case microdollar cost up front via `src/video_studio/grow/budget.py` under the shared advisory lock `budget._LOCK_KEY = 0x5653_4147` (`src/video_studio/agent/budget.py:23`), sets `max_retries=0` on the transport so retries are accounted explicitly, verifies the returned `model` prefix (`src/video_studio/agent/runner.py`), and refuses to fall back to a higher-priced model on `429`/`5xx`.

### 1.2 The CMO Orchestrator (`src/video_studio/grow/orchestrator.py`)

The CMO Orchestrator is the Growth counterpart to `director/plan.py: run_brief` (`src/video_studio/director/plan.py:48`):

- **Inputs** (all third-party text wrapped inside `{"untrusted_data": ...}` per `src/video_studio/agent/runner.py:31-38,404`):
  - `SiteSnapshot` digest (domain, value proposition extracted from homepage/docs, sitemap page inventory, top technical SEO defects, AI-crawler access flags).
  - `SiteFactSheet` (verified product claims, pricing tiers if public, supported integrations, canonical URLs).
  - Optional GSC top opportunity queries (queries where impressions are non-zero and position is `4..25` or CTR trails site median) and GA4 top converting landing pages.
  - Tenant memory (`AgentNote` rows from `src/video_studio/db.py:604-615`), `ChannelConfig` (`audience`, `niche`, `tone`, `restrictions`, `calls_to_action` from `src/video_studio/channels.py:88-112`), and recent rejection reasons (`grow_work_items.rejected_reason`) so rejected angles are not re-pitched.
- **Outputs**:
  - **30-Day Plan mode**: Produces `GrowthPlanSpec` containing positioning summary, 3–5 content pillars, prioritized technical/citation fixes for Week 1, and 30 concrete day slots (`day: 1..30`) naming exact `kind`, target URL or target query, angle, fact IDs to cite from `SiteFactSheet`, and channel format.
  - **Daily Morning Pass mode**: Selects today's due items from the active 30-day plan, adjusts priorities when fresh GSC/GA4 snapshots reveal a newly rising query or broken page, caps total items at the workspace's daily slate limit (default `5`), and hands typed `SpecialistBrief` objects to the worker pool.
- **Hard boundaries**: The CMO Orchestrator has **no external HTTP tools, no shell, and no database write tools**. Its output is validated by Pydantic; any hallucinated `fact_id` or off-domain target URL is rejected in Python before specialist dispatch.

### 1.3 Specialist Agents (`anthropic/claude-haiku-5.5`)

Each specialist is implemented as a pure stage + gate pair `(run_<specialist>, gate_<specialist>)` following `STAGES` in `src/video_studio/director/runner.py:56-74`. When `gate_<specialist>` fails, the specialist receives the structured gate errors inside `untrusted_data` for at most **one** repair pass (`max_retries = 1`); if it still fails, the item stays in `draft` with `gate_report` recorded and does **not** enter `needs_approval`.

| Specialist ID | Work Item `kind` | Inputs | Output Payload (`GrowWorkItem.payload`) | Deterministic Python Gate (`gate_<specialist>`) |
|---|---|---|---|---|
| **`site_auditor`** | `seo_fix` | Crawled page HTML metadata (`<title>`, `<meta>`, canonicals, `H1–H3`, status codes, `alt` attributes, internal link graph, `schema.org` JSON-LD) + optional GSC page CTR/impression rows | Target page URL, issue category (`missing_meta`, `duplicate_title`, `broken_internal_link`, `missing_schema`, `thin_h1`, `canonical_mismatch`), unified diff / HTML head snippet, plain-English rationale citing exact crawled evidence | Verifies target URL is in `SiteSnapshot`; proposed `<title>` is `30..65` chars; meta description is `120..160` chars; JSON-LD parses as valid JSON with `@context == "https://schema.org"`; internal links resolve `200` in `SiteSnapshot`; zero invented numbers (`rules.numbers_in` in `src/video_studio/research/rules.py:114`). |
| **`ai_citation`** | `ai_citation_fix` | `robots.txt` AST (`GPTBot`, `OAI-SearchBot`, `PerplexityBot`, `ClaudeBot`, `Google-Extended`), `/llms.txt` status, page entity/FAQ structure, `SiteFactSheet` | Concrete artifacts to make the tenant's own pages extractable and attributable by answer engines: `robots.txt` diff, `/llms.txt` + `/llms-full.txt` drafts (following `llmstxt.org` layout as in `src/video_studio/llms.py:1-40`), answer-first summary blocks (`40..80` words), and `FAQPage` / `SoftwareApplication` / `Organization` JSON-LD | Validates `/llms.txt` Markdown link targets exist in `SiteSnapshot`; JSON-LD validates against schema keys; blocks any fabricated third-party award, benchmark, or fake external citation; enforces `rules.claim_numbers` parity with `SiteFactSheet` (`src/video_studio/research/rules.py:109`). |
| **`article_writer`** | `article` | Target query/topic brief, `SiteFactSheet` (plus `FactSheet` from `src/video_studio/research/` when `unresearched_medical` triggers), internal link catalog, brand `tone` & `restrictions` | Slug, `<title>`, meta description, full Markdown + sanitized HTML body (`800..2,200` words), `H1/H2/H3` outline, contextual internal links, `Article` JSON-LD, cited source list | Enforces `grow/seo_checks.py` (single `H1`, non-skipping headings, primary query in title/slug/first 150 words, meta lengths, valid internal URLs, zero external links outside cited sources) + `src/video_studio/research/rules.py:96-118` (`sentence_violations`, `numbers_in <= claim_numbers`) + `unresearched_medical` check (`src/video_studio/research/__init__.py:77`). |
| **`x_writer`** | `x_post` | Pillar/article/video hook brief, `SiteFactSheet`, `ChannelConfig.restrictions`, UTM link builder | Single post or thread (`1..6` posts), optional media reference (`job_id` cover/clip or brand asset), UTM-tagged canonical URL | Verifies X weighted character count `<= 280` per post; `<= 2` hashtags (`metadata._HASHTAG` in `src/video_studio/metadata.py:44`); no banned engagement-bait phrases; numbers match `SiteFactSheet`; appends configured `social_disclosure_tag` if set. |
| **`linkedin_writer`** | `linkedin_post` | Founder/company voice notes (`AgentNote`), insight/article/video brief, `SiteFactSheet` | Post text (`<= 3,000` chars) with `<= 210`-char pre-fold hook, structured whitespace, optional attachment ref (`job_id` MP4 or `article` link with UTM) | Verifies length `<= 3,000` chars; zero engagement-bait patterns (e.g., *"Comment 'GUIDE' and I'll DM"*); claim/number grounding against `SiteFactSheet`; brand `restrictions` and disclosure checks. |
| **`reddit_drafter`** | `reddit_reply` | Read-only Reddit search hits (thread URL, title, body, age, flair) + fetched `/r/{sub}/about/rules` + `SiteFactSheet` | **Draft-only** reply Markdown, thread permalink, subreddit rule summary, mandatory affiliation disclosure sentence, human posting checklist | **Strict policy gate (`grow/policy.py`)**: Rejects any subreddit whose rules forbid commercial/affiliated participation (`no_self_promo`); blocks links when subreddit bans links; requires explicit first-person affiliation disclosure naming the tenant's company/product; rejects astroturfing phrasing; **hard-blocks any transition past `approved` (never scheduled, never auto-posted)**. |
| **`ugc_video`** | `ugc_video` | Video hook/angle brief from plan, `ChannelProfile` (`template`, `voice`, `caption_style`, `disclosures`), `SiteFactSheet` | Stage 1 (pre-approval, cheap): FilmFusion `Draft` (`src/video_studio/db.py:174`, `src/video_studio/draft_api.py`) + 9:16 shot/hook brief. Stage 2 (post-approval or explicit preview): enqueued FilmFusion `Job` (`src/video_studio/jobs.py`, `src/video_studio/pipeline.py` or `src/video_studio/director/runner.py`) -> verified `1080x1920` `output.mp4` + `captions.srt` + `cover.jpg` (`src/video_studio/metadata.py`) + linked `Publication` (`src/video_studio/publications.py`) | Stage 1 checks word-count vs. target `duration_s` (`15..60 s`), spoken hook in first 3 s, `SiteFactSheet` number parity, and `unresearched_medical`. Stage 2 runs `ffprobe` render verification (`src/video_studio/render.py`) + `AgentOutcome` checks (`src/video_studio/agent/grader.py:137-166`: `video_file`, `shape` `1080x1920`, `audio_not_silent > -60 dB`, `captions_timing`, `must_mention`). |

> **Supporting Deterministic Analyzers (No Separate Chat Loops)**: Keyword opportunity ranking (GSC impression-vs-CTR gap scoring), sitemap diffing across crawls, and daily performance digests run as pure Python functions in `src/video_studio/grow/signals.py` feeding the CMO Orchestrator's input context. This delivers full multi-specialty coverage without spawning unbounded agent-to-agent chatter.

---

## 2. Inputs & Connectors

### 2.1 Polite, SSRF-Guarded Site Crawler (`src/video_studio/grow/crawl.py`)

Every crawl — whether from a pasted URL on the free lead-magnet route or a scheduled workspace refresh — runs through a dedicated polite crawler built on `httpx` + `src/video_studio/providers/netguard.py` + the caching/throttling pattern of `CachedHttp` (`src/video_studio/research/http.py:26`):

1. **`robots.txt` Compliance (Mandatory, Fail-Closed)**:
   - Before fetching any path on an origin, the crawler requests `https://<host>/robots.txt` using explicit User-Agent `AIVIDIO-GrowBot/1.0 (+https://aividio.ai/bot)` and parses it with `urllib.robotparser.RobotFileParser`.
   - Every candidate page URL is checked via `rp.can_fetch("AIVIDIO-GrowBot", url)` and `rp.can_fetch("*", url)`. Disallowed paths are skipped and logged in `SiteSnapshot.skipped_by_robots`. If `/` itself is disallowed, the crawl halts immediately (`422 Unprocessable Content`, `code="robots_disallowed"`) with zero further HTTP requests and zero LLM spend.
   - `Crawl-delay` directives in `robots.txt` are honoured with a hard floor of `0.5 s` between requests to the same host (clamped up to `10.0 s`; if a site requests `Crawl-delay > 10`, page count scales down to fit the crawl deadline).
   - Simultaneously, `robots.txt` is parsed for AI-search bot user-agents (`GPTBot`, `OAI-SearchBot`, `ChatGPT-User`, `PerplexityBot`, `ClaudeBot`, `Claude-SearchBot`, `Google-Extended`, `Applebot-Extended`) as a first-class input for `ai_citation`.
2. **SSRF, Explicit Port `443` Pinning & DNS-Rebinding Defense (`src/video_studio/providers/netguard.py:27-54`)**:
   - Note that existing `netguard.require_public_https(url)` (`src/video_studio/providers/netguard.py:48-54`) calls `public_addresses(parts.hostname, parts.port or 443)` and therefore allows explicit non-443 ports (such as `:8443`, `:6379`, or `:9200`) on public IPs. To prevent high-port probing via user-supplied crawl or webhook URLs, `grow/crawl.py` defines `require_public_https_443(url: str) -> list[str]`, which rejects any URL where `parts.scheme != "https"`, `not parts.hostname`, `parts.username is not None or parts.password is not None`, or **`parts.port not in (None, 443)`** (raising `ProviderError("refusing non-443 port", retryable=False)`) before calling `netguard.public_addresses(parts.hostname, 443)` (`src/video_studio/providers/netguard.py:27-45`).
   - `netguard.public_addresses(host, 443)` resolves DNS **once** per hop, rejecting loopback (`127.0.0.0/8`, `::1`), RFC1918 private networks, link-local / cloud metadata (`169.254.169.254`), multicast, and NAT64/IPv4-compatible embedded non-global addresses (`64:ff9b::/96`, `::/96` via `_embedded_ipv4_is_global` at `src/video_studio/providers/netguard.py:19-24`). The HTTP transport connects directly to the validated IP on port `443` with SNI/Host header preserved, following at most `MAX_REDIRECTS = 3` redirects and re-validating every redirect target through `require_public_https_443` (matching `src/video_studio/studio/jobs.py:642-673: _get`).
3. **Resource Bounds & Sanitisation**:
   - Free 30-day URL plan: max `25` HTML pages (`sitemap.xml` + `/llms.txt` + BFS from `/` within registrable host), `2 MiB` max response body per page, `10 s` per-request timeout, `30 s` wall-clock crawl deadline.
   - Authenticated tenant workspace crawl: max `250` HTML pages, `120 s` wall-clock deadline, incremental ETag / `Last-Modified` conditional GETs cached under `<data_dir>/tenants/<tenant_id>/grow/<workspace_id>/crawl-cache/`.
   - HTML parser strips `<script>`, `<style>`, `<noscript>`, `<svg>`, HTML comments, `display:none` / `aria-hidden="true"` / zero-font hidden prompt-injection spans, and stores clean text + structural metadata (`status_code`, `canonical`, `title`, `meta_description`, `og:*`, `headings`, `json_ld`, `internal_links`, `images_missing_alt`, `sha256`).

### 2.2 Google Search Console & GA4 OAuth per Tenant (`src/video_studio/grow/google_connectors.py`)

Both Google integrations are **strictly optional** (Grow works from a URL alone) and **strictly read-only** when connected:

| Connector | OAuth Scope (Least Privilege) | Binding Verification Call (Pre-Save) | Synced Signals (`grow_metric_snapshots`) |
|---|---|---|---|
| **Google Search Console (`gsc`)** | `https://www.googleapis.com/auth/webmasters.readonly` | `webmasters.sites().get(siteUrl=target)` must succeed and match the workspace's normalized domain (`sc-domain:<domain>` or `https://<domain>/`) | Daily `searchAnalytics.query` (`dimensions=["query", "page", "date"]`, last 28d + 7d): `clicks`, `impressions`, `ctr`, `position`; `sitemaps.list` status. |
| **Google Analytics 4 (`ga4`)** | `https://www.googleapis.com/auth/analytics.readonly` | `analyticsadmin.properties().get(name=property_id)` + `dataStreams.list` verifying a Web stream's `defaultUri` matches the workspace domain | Daily `analyticsdata.properties().runReport`: organic sessions, engaged sessions, key events (`conversions`) by `landingPagePlusQueryString` and `sessionSource` / `sessionMedium` / `sessionCampaignName` (including AI-engine referrers and `utm_campaign=grow_*`). |

Connector binding extends the pattern in `src/video_studio/channels.py:224-259` (`bind_credential` / `open_credential`) and `src/video_studio/channel_api.py:48-56` (`CredentialIn`):

- **Domain-layer `token_uri` pinning**: In existing `src/video_studio/channel_api.py:56`, `token_uri: Literal["https://oauth2.googleapis.com/token"] = "https://oauth2.googleapis.com/token"` is validated on the FastAPI request model `CredentialIn`, whereas `src/video_studio/channels.py:236` only checks `{"client_id", "client_secret", "refresh_token"} - authorized_user.keys()` and `src/video_studio/youtube.py:98` passes `authorized_user` directly to `Credentials.from_authorized_user_info`. Because Grow supports both REST and direct CLI/domain credential binding (`video-studio grow connect gsc --credentials gsc_oauth.json`), `grow/google_connectors.py` validates every credential through a domain-level `GoogleAuthorizedUser(BaseModel)` schema enforcing `token_uri: Literal["https://oauth2.googleapis.com/token"] = "https://oauth2.googleapis.com/token"` **inside `bind_google_credential` and `open_google_credential`** before calling `Credentials.from_authorized_user_info` or `tenant_secrets.seal`, preventing any CLI, MCP, or REST caller from supplying a custom `token_uri` (SSRF).
- Refresh credentials are encrypted at rest with `tenant_secrets.seal(settings.signing_secret, tenant_id, payload)` (`src/video_studio/tenant_secrets.py:31-34`, AES-256-GCM with `tenant_id.bytes` as AEAD associated data).
- `open_google_credential` re-checks `connector.tenant_id`, `connector.workspace_id`, and `connector.external_target_id` before every sync; changing a workspace's domain clears bound credentials automatically.

### 2.3 Outbound Publishing & Export Connectors

| Destination | Connector Mode | Scope / Auth | Fallback Without Connector |
|---|---|---|---|
| **YouTube / Shorts** | Existing `ChannelProfile` + `Publication` (`src/video_studio/channels.py`, `src/video_studio/publications.py`, `src/video_studio/youtube.py`) | `youtube.upload` + `youtube.readonly` bound to single `UC...` channel | Signed download of `1080x1920` `output.mp4`, `captions.srt`, `cover.jpg`, `metadata.json` |
| **X (Twitter)** | `grow_connectors` (`kind="x"`) | OAuth 2.0 PKCE user context (`tweet.read`, `tweet.write`, `users.read`, `offline.access`), bound to verified `x_user_id` via `GET /2/users/me` | Copy-ready post/thread text + downloadable media asset |
| **LinkedIn** | `grow_connectors` (`kind="linkedin"`) | OAuth 2.0 (`openid`, `profile`, `w_member_social` or `w_organization_social`), bound to verified `urn:li:person:...` / `urn:li:organization:...` | Copy-ready post text + downloadable asset |
| **Blog / CMS** | `grow_connectors` (`kind="cms_webhook"`) | Tenant-configured HTTPS endpoint on port `443` guarded by `grow/crawl.py: require_public_https_443` + HMAC-SHA256 signature (`src/video_studio/webhooks.py`), **draft status only** | Downloadable bundle (`article.md`, `article.html`, `schema.json`, `seo_report.json`) |
| **Site SEO / AI Citation** | Patch / artifact export only | **None** (Grow never holds write access to tenant DNS, CDN, or production HTML) | Unified diff, copyable `<head>` / JSON-LD blocks, downloadable `llms.txt` & `robots.txt.patch` |
| **Reddit** | Read-only discovery only | App-only OAuth `read` scope for thread search & `/r/{sub}/about/rules` (**no per-tenant write credential exists**) | Human copy-paste after approval, with thread permalink & subreddit rule checklist |

---

## 3. Free 30-Day Plan from a URL (Lead Magnet, No Card)

A prospective user (or developer testing via CLI) can generate a complete, site-specific 30-day marketing plan from nothing more than a public website URL — with **no credit card** and **no OAuth setup required**.

### 3.1 Execution Pipeline (`grow/free_plan.py`)

```
URL (`https://acme.example`)
  │
  ├─ 1. Canonicalize to origin root `https://<normalized_domain>/` & validate via `require_public_https_443`
  ├─ 2. Check 7-day domain cache (`grow_lead_domain_cache` fresh -> mint new `grow_lead_plans` row + fresh `claim_token`, $0.00 spend)
  ├─ 3. Check IP rate limit + reserve under `budget._LOCK_KEY` (`0x5653_4147`) against `VS_GROW_FREE_PLAN_MAX_USD`, `VS_GROW_FREE_DAILY_BUDGET_USD` & `agent_monthly_budget_usd`
  ├─ 4. Polite shallow crawl (`<= 25` pages, `<= 30 s`, strict `robots.txt`) -> `SiteSnapshot` + `SiteFactSheet`
  ├─ 5. Deterministic audit pass -> top SEO defects + AI-crawler / `llms.txt` readiness findings
  ├─ 6. 1x `z-ai/glm-5.3` CMO Orchestrator call -> 30-day calendar (`Day 1..30`) grounded in crawled pages
  └─ 7. 3x `anthropic/claude-haiku-5.5` Day-1 sample drafts (`1 seo_fix`, `1 x_post`, `1 ugc_video` script brief)
        │
        ▼
  Upsert `grow_lead_domain_cache` + insert new `grow_lead_plans` row with fresh one-time `claim_token` (SHA-256 hash stored, 7d TTL)
```

### 3.2 Hard Cost Cap, Cache Isolation & Abuse Controls

Because an unauthenticated, no-card endpoint is an immediate target for wallet-draining abuse and cache-poisoning, five controls fail closed before any paid API call runs:

| Setting (`src/video_studio/config.py`) | Default | Enforcement Mechanism |
|---|---|---|
| `VS_GROW_PUBLIC_FREE_PLAN_ENABLED` | `False` | Off by default on self-hosted deployments (like `agent_enabled: bool = False` at `src/video_studio/config.py:89`). Authenticated tenants run `video-studio grow plan <url>` against their own tenant-scoped `GrowWorkspace` (`POST /v1/grow/workspaces/{id}/plans`) when `VS_GROW_ENABLED=True`, never touching `POST /v1/grow/free-plans` or the public domain cache. |
| `VS_GROW_FREE_PLAN_MAX_USD` | `0.05` (`50,000` micros) | Hard per-plan ceiling enforced via `grow/budget.py: reserve_free_plan_call`. Note that existing `budget.reserve(settings, tenant_id, run_id, amount)` (`src/video_studio/agent/budget.py:112-133`) requires non-null `tenant_id` and `run_id` (`ForeignKey("agent_runs.id")`, where `AgentRun.tenant_id` at `src/video_studio/db.py:434` is `NOT NULL`), enforces `settings.agent_max_usd_per_run` (`:117`), and hardcodes `model=settings.agent_model` (`:127`). Instead, `AgentLedgerEntry` (`src/video_studio/db.py:628-629`) already defines `tenant_id` and `run_id` as nullable (`Mapped[uuid.UUID | None]`), and migration `0030_grow.py` adds `grow_lead_plan_id` (`ForeignKey("grow_lead_plans.id", ondelete="SET NULL")`). `reserve_free_plan_call` writes `AgentLedgerEntry(tenant_id=None, run_id=None, grow_lead_plan_id=lead_plan.id, model=model, ...)` and caps total `_charged()` for `grow_lead_plan_id` at `50,000` micros (`$0.05`). **Zero paid image, video, or TTS calls** run during free-plan generation. |
| `VS_GROW_FREE_DAILY_BUDGET_USD` | `5.00` (`5,000,000` micros) | Deployment-wide UTC daily cap for all unauthenticated lead-magnet plans combined (`grow_lead_plan_id IS NOT NULL`), serialized under the **same** Postgres advisory lock `budget._LOCK_KEY = 0x5653_4147` (`"VSAG"`, `src/video_studio/agent/budget.py:23`) and simultaneously checked against `budget.spent_micros(db, now) + amount <= to_micros(settings.agent_monthly_budget_usd)` (`src/video_studio/agent/budget.py:100-105,119`). When reached, `POST /v1/grow/free-plans` answers `429 Too Many Requests` with `Retry-After` until `00:00 UTC`. |
| `VS_GROW_FREE_CACHE_TTL_S` | `604800` (7 days) | Stored in `grow_lead_domain_cache`, keyed strictly on canonical origin root `https://<normalized_domain>/` (any path other than `/`, query string, or fragment is rejected with `422` on `POST /v1/grow/free-plans` so deep/private URLs are never cached). On a cache hit within 7 days, the server copies `{snapshot_json, plan_json, samples_json}` from `grow_lead_domain_cache` into a **brand-new** `grow_lead_plans` row with a fresh one-time `claim_token` at `$0.00` marginal LLM cost. |
| Rate limits (`src/video_studio/ratelimit.py`) | `3 / 24h / IP`, `1` inflight / domain | Atomic Redis Lua token bucket (`src/video_studio/ratelimit.py:1-50`); public web form additionally gated by Cloudflare Turnstile when web UI ships. |

### 3.3 Decoupled Domain Cache & Per-Submission `claim_token`

Separating `grow_lead_domain_cache` (1 row per `normalized_domain`) from `grow_lead_plans` (1 row per `POST /v1/grow/free-plans` call) eliminates three failure modes:

1. **Fresh `claim_token` on every cache hit**: Because the plaintext `claim_token` is never stored (only `hash_key(claim_token)` from `src/video_studio/db.py:750`), a repeat submission of `https://acme.example` within 7 days reads `snapshot_json`, `plan_json`, and `samples_json` from `grow_lead_domain_cache` (`cost_micros = 0`) and inserts a **new** `grow_lead_plans` row with a newly generated `claim_token = secrets.token_urlsafe(32)`. Earlier callers' unredeemed tokens remain valid until their `expires_at`.
2. **No competitor/bot claim lockout**: When a caller redeems `POST /v1/grow/plans/claim` (`video-studio grow claim <claim_token>`), only *that specific* `grow_lead_plans` row gets `claimed_at = utcnow()` and `claimed_by_tenant_id = tenant_id` (so that exact `claim_token` cannot be replayed a second time, returning `409 Conflict`). If a bot or competitor previously generated and claimed their own free plan for `acme.example` into their own tenant, the legitimate site owner can still request `POST /v1/grow/free-plans` (served from `grow_lead_domain_cache` at `$0.00`) and claim their own `claim_token` into their own tenant's `GrowWorkspace` (`uq_grow_workspaces_tenant_id` is scoped per `(tenant_id, domain)`).
3. **Zero cross-caller data leak from authenticated tenants**: `POST /v1/grow/free-plans` accepts only unauthenticated public origin root URLs (`https://<normalized_domain>/`). Authenticated tenants generating a plan via `video-studio grow plan <url>` (with `VS_API_KEY`) or `POST /v1/grow/workspaces/{id}/plans` execute exclusively against `grow_site_snapshots` and `grow_plans` scoped to `tenant_id == current_tenant`, never reading from or writing to `grow_lead_domain_cache` or `grow_lead_plans`.

---

## 4. The Daily Approval Queue

Every morning in the workspace's configured IANA timezone (dispatched by `src/video_studio/agent/schedules.py` with `AgentOccurrence` `(schedule_id, scheduled_for)` uniqueness and row-locked `FOR UPDATE SKIP LOCKED` claims), Grow prepares the day's slate and places passing items in `needs_approval`.

### 4.1 Work Item State Machine

The lifecycle adapts the battle-tested `Publication` state machine (`src/video_studio/publications.py` and `docs/PUBLICATIONS.md`) across all seven Grow item kinds:

```
                         ┌─────────────── regenerate / agent repair ───────────────┐
                         ▼                                                         │
  [Specialist] ──► draft ──(deterministic gates pass)──► needs_approval ───────────┼──(human reject)──► rejected
                                                           │         ▲             │
                                  human approve            │         │ material    │
                           (content_version + sha256)      │         │ PATCH edit  │
                                                           ▼         │             │
                                                       approved ─────┘             │
                                                       │      │                    │
                        ┌──────────────────────────────┘      └──────────┐         │
                        │ (human-applied / export-only:                  │ (connector bound: X, LinkedIn,
                        │  reddit_reply, seo_fix,                        │  YouTube via Publication, CMS draft)
                        │  ai_citation_fix, or no connector)             ▼
                        ▼                                    publish_at > now ?
                 (terminal ready state:                       ├── yes ──► scheduled ──(material edit -> needs_approval)
                  human copies / downloads)                   │               │
                                                              └── no  ──┐     │ (publish_at <= now)
                                                                        ▼     ▼
                                                                      publishing (worker 15m lease, SKIP LOCKED)
                                                                      │   │   │
                                           ┌──────────────────────────┘   │   └──────────────────────────┐
                                           ▼                              ▼                              ▼
                                       published                       failed                reconciliation_required
                                  (external_id + URL)         (retryable -> scheduled/       (outcome_unknown / lease
                                                               approved w/ backoff;           expired; NEVER retried
                                                               permanent -> failed)           automatically)

  canceled: reachable by human from draft, needs_approval, approved, scheduled, failed, or reconciliation_required.
```

### 4.2 Optimistic Version & Checksum Pinning on Approval

Following `publications.approve(pub, metadata_version, artifact_sha256)` (`src/video_studio/publications.py:259-275`):

1. Every `GrowWorkItem` maintains `content_version: int` (starts at `1`) and `content_sha256: str` (hex SHA-256 over canonical JSON of `{kind, payload, connector_id, external_target_id, publish_at, artifact_sha256}`).
2. `POST /v1/grow/items/{id}/approve` requires `{"content_version": N, "content_sha256": "<64-hex>"}`. If a concurrent edit or regeneration changed either value after the reviewer loaded the item, the server refuses with `409 Conflict` rather than publishing unseen text.
3. For `ugc_video` items:
   - Approving the script brief (`stage="script"`, `job_id=None`) transitions the script to `approved_script`, enqueues the FilmFusion `Job` (`src/video_studio/api.py: create_job`), and once `output.mp4` passes `ffprobe` + `AgentOutcome` grading (`src/video_studio/agent/outcomes.py`), updates `content_version += 1` with `artifact_sha256 = sha256_file(output.mp4)` and returns the item to `needs_approval` so the human approves the **rendered video** before any YouTube/social upload (`Publication` in `src/video_studio/publications.py`).

### 4.3 Human Edits & Learning Loop

- `PATCH /v1/grow/items/{id}` edits only user-mutable fields (`title`, `payload` body/posts/diff, `publish_at`, `connector_id`) while the item is in `draft`, `needs_approval`, `approved`, `scheduled`, or `failed`. System-linked artifact IDs (`draft_id`, `job_id`, `publication_id`) are read-only and absent from `ItemPatch`.
- **Cross-tenant & cross-workspace `connector_id` guard**: When `connector_id` is set or changed on `PATCH /v1/grow/items/{id}`, both the composite foreign key `(connector_id, tenant_id, workspace_id) REFERENCES grow_connectors(id, tenant_id, workspace_id)` and an explicit domain query (`GrowConnector.id == body.connector_id, GrowConnector.tenant_id == tenant_id, GrowConnector.workspace_id == item.workspace_id`) verify that the connector belongs to the **same tenant and workspace** (`404 Not Found` if absent or owned by another tenant/workspace) and that `connector.kind` matches `item.kind` (e.g., `x_post -> "x"`, `linkedin_post -> "linkedin"`, `article -> "cms_webhook"`; `422` otherwise).
- Any material change increments `content_version += 1`, recomputes `content_sha256`, writes an immutable `GrowItemRevision` row (`actor="human"`, unified diff), clears `approved_version` / `approved_sha256` / `approved_at`, and moves an `approved` or `scheduled` item back to `needs_approval` (`publications.edit` pattern in `src/video_studio/publications.py:216-256`).
- `POST /v1/grow/items/{id}/reject` moves the item to `rejected` and records `rejected_reason` (`off_brand | wrong_claim | duplicate_topic | bad_timing | policy_risk`) plus an optional human note (`<= 300` chars, scrubbed for secret patterns just like `AgentNote` in `docs/AGENT.md#memory`) so subsequent CMO Orchestrator passes steer away from rejected framing.

### 4.4 Safe Bulk Approval (`POST /v1/grow/items/bulk-approve`)

Morning review must be fast without sacrificing review integrity:

- **Explicit versioned manifest, never a blind wildcard**: `bulk-approve` accepts `{"items": [{"id": uuid, "content_version": int, "content_sha256": str, "publish_at": datetime | "next_slot" | null}]}` (max `25` items per call). There is **no** `"approve_all": true` flag — the CLI or dashboard must have fetched and rendered every item's summary, destination, and checksum before constructing the batch.
- **Per-item eligibility guardrails**:
  - Items of kind `reddit_reply` **cannot** be scheduled or auto-published via `bulk-approve` (if included with `action="approve_copy_only"`, they transition only to `approved` for manual human copy; any `publish_at` or `connector_id` on a `reddit_reply` returns `422`).
  - Items flagged `medical=True` (`src/video_studio/research/__init__.py`) or `ugc_video` items whose final MP4 has not yet been rendered require individual single-item approval (`409` in bulk response with `reason="requires_individual_review"`).
  - Returns deterministic per-item results `{approved: [...], conflicts: [...]}` and commits individual `grow_audit_events` rows for each approved item.

### 4.5 What Is NEVER Automatic (Hard Architectural Prohibitions)

| Action | Architectural Enforcement |
|---|---|
| **Publishing any item without human approval** | Worker `claim_next` queries `state IN ('approved', 'scheduled') AND approved_version = content_version AND approved_sha256 = content_sha256 AND approved_by_key_id IS NOT NULL`. No agent tool in `src/video_studio/agent/tools.py` or scheduled worker can set `approved_*` (`docs/agent/EDIT-SURFACE.md`). |
| **Posting, replying, voting, or DMing on Reddit** | Zero Reddit write scopes requested; `grow_connectors` DB `CheckConstraint` forbids `kind = 'reddit'`; `grow_work_items` DB `CheckConstraint` forbids `kind = 'reddit_reply' AND state IN ('scheduled', 'publishing', 'published')`; no Reddit write client exists in the codebase. |
| **Mutating a tenant's live website, DNS, or `robots.txt`** | `seo_fix` and `ai_citation_fix` emit patches/files only; `cms_webhook` pushes `status: "draft"` payloads only. |
| **Retrying an external post with unknown outcome** | Network timeout, 5xx after bytes sent, or worker crash during `publishing` expires lease into `reconciliation_required` (`publications.expire_leases` pattern in `src/video_studio/publications.py:331-351`). Operator/user must reconcile or confirm absence before re-queueing. |
| **Fake engagement (likes, reposts, follows, comment pods, astroturf personas)** | No engagement/follow/vote endpoints implemented on any connector; `grow/policy.py` rejects astroturfing or fabricated testimonial copy. |
| **Changing budgets, grants, connectors, or Stripe plans via an agent** | Routes under `/v1/grow/workspaces/*`, `/v1/grow/connectors/*`, and `/v1/billing/*` have `tool = none` in `docs/agent/EDIT-SURFACE.md`. |

---

## 5. Data Model, Migrations Sketch & Surface Rollout Order

### 5.1 PostgreSQL Data Model & Alembic Migration Sketch (`migrations/versions/0030_grow.py`)

All tenant tables enforce `tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE`, composite `(id, tenant_id)` / `(id, tenant_id, workspace_id)` unique keys, and composite foreign keys so cross-tenant or cross-workspace references are impossible at the database constraint layer. Unauthenticated free 30-day lead-magnet cache entries (`grow_lead_domain_cache`) and per-submission claim tokens (`grow_lead_plans`) live in **separate tables** so no tenant table ever permits `tenant_id IS NULL`. Before deleting a `grow_connectors` row (`DELETE /v1/grow/connectors/{connector_id}`), the domain handler clears `grow_work_items.connector_id = None` (and moves affected `scheduled` items back to `needs_approval`) in the same transaction so `NOT NULL` columns (`tenant_id`, `workspace_id`) on `grow_work_items` are never nulled.

```python
# Sketch for migrations/versions/0030_grow.py (revises current head, e.g. "0029")
def upgrade() -> None:
    # 1a. 7-day public origin-root cache for unauthenticated free plans (decoupled from per-caller claim tokens)
    op.create_table(
        "grow_lead_domain_cache",
        sa.Column("normalized_domain", sa.String(255), primary_key=True),
        sa.Column("root_url", sa.String(2048), nullable=False),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column("plan_json", sa.JSON(), nullable=False),
        sa.Column("samples_json", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    # 1b. Per-submission claimable lead-magnet plans (each POST /v1/grow/free-plans gets its own fresh claim_token)
    op.create_table(
        "grow_lead_plans",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("normalized_domain", sa.String(255), nullable=False),
        sa.Column("root_url", sa.String(2048), nullable=False),
        sa.Column("claim_token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column("plan_json", sa.JSON(), nullable=False),
        sa.Column("samples_json", sa.JSON(), nullable=False),
        sa.Column("cost_micros", sa.BigInteger(), nullable=False),
        sa.Column(
            "claimed_by_tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_grow_lead_plans_domain_created", "grow_lead_plans", ["normalized_domain", "created_at"])

    # 2. Tenant workspace (one per tracked domain per tenant; holds daily budget & kill switch)
    op.create_table(
        "grow_workspaces",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("domain", sa.String(255), nullable=False),
        sa.Column("root_url", sa.String(2048), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("brand_kit_id", sa.Uuid(), sa.ForeignKey("presets.id", ondelete="SET NULL"), nullable=True),
        sa.Column(
            "default_channel_profile_id",
            sa.Uuid(),
            sa.ForeignKey("channel_profiles.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "daily_schedule_id", sa.Uuid(), sa.ForeignKey("agent_schedules.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("daily_budget_micros", sa.BigInteger(), nullable=False, server_default="1000000"),  # $1.00 default
        sa.Column("daily_slate_limit", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("disclosures", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("killed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("kill_reason", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "domain", name=op.f("uq_grow_workspaces_tenant_id")),
        sa.UniqueConstraint("id", "tenant_id", name=op.f("uq_grow_workspaces_id_tenant")),
        sa.CheckConstraint("daily_budget_micros >= 0", name=op.f("ck_grow_workspaces_budget_nonneg")),
        sa.CheckConstraint("daily_slate_limit BETWEEN 1 AND 20", name=op.f("ck_grow_workspaces_slate_bounds")),
    )

    # 3. Per-tenant OAuth & webhook connectors (sealed via tenant_secrets; Reddit forbidden here)
    op.create_table(
        "grow_connectors",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("external_target_id", sa.String(255), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("credential_sealed", sa.Text(), nullable=False),
        sa.Column("bound_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(200), nullable=True),
        sa.ForeignKeyConstraint(
            ["workspace_id", "tenant_id"],
            ["grow_workspaces.id", "grow_workspaces.tenant_id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("workspace_id", "kind", "external_target_id", name=op.f("uq_grow_connectors_workspace_id")),
        sa.UniqueConstraint("id", "tenant_id", "workspace_id", name=op.f("uq_grow_connectors_id_tenant_workspace")),
        sa.CheckConstraint(
            "kind IN ('gsc', 'ga4', 'x', 'linkedin', 'cms_webhook')",
            name=op.f("ck_grow_connectors_kind_allowed"),  # Reddit write credentials cannot exist
        ),
    )

    # 4. Crawled site snapshots & grounded SiteFactSheet
    op.create_table(
        "grow_site_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("pages_crawled", sa.Integer(), nullable=False),
        sa.Column("robots_summary", sa.JSON(), nullable=False),
        sa.Column("llms_txt_present", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("factsheet", sa.JSON(), nullable=False),
        sa.Column("audit_summary", sa.JSON(), nullable=False),
        sa.Column("artifact_dir", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "tenant_id"],
            ["grow_workspaces.id", "grow_workspaces.tenant_id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "id",
            "tenant_id",
            "workspace_id",
            name=op.f("uq_grow_site_snapshots_id_tenant_workspace"),
        ),
    )

    # 5. 30-day growth plans
    op.create_table(
        "grow_plans",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("orchestrator_model", sa.String(100), nullable=False),
        sa.Column("pillars", sa.JSON(), nullable=False),
        sa.Column("days", sa.JSON(), nullable=False),  # 30 typed day entries
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "tenant_id"],
            ["grow_workspaces.id", "grow_workspaces.tenant_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "tenant_id", "workspace_id"],
            [
                "grow_site_snapshots.id",
                "grow_site_snapshots.tenant_id",
                "grow_site_snapshots.workspace_id",
            ],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("id", "tenant_id", "workspace_id", name=op.f("uq_grow_plans_id_tenant_workspace")),
    )

    # 6. Daily approval queue items
    op.create_table(
        "grow_work_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=True),
        sa.Column("plan_day", sa.Integer(), nullable=True),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("state", sa.String(28), nullable=False, server_default="draft"),
        sa.Column("specialist_model", sa.String(100), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("gate_report", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("content_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("approved_version", sa.Integer(), nullable=True),
        sa.Column("approved_sha256", sa.String(64), nullable=True),
        sa.Column("approved_by_key_id", sa.Uuid(), sa.ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_reason", sa.String(64), nullable=True),
        sa.Column("rejected_note", sa.String(300), nullable=True),
        sa.Column("connector_id", sa.Uuid(), nullable=True),
        sa.Column("draft_id", sa.Uuid(), sa.ForeignKey("drafts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("publication_id", sa.Uuid(), sa.ForeignKey("publications.id", ondelete="SET NULL"), nullable=True),
        sa.Column("publish_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("external_id", sa.String(255), nullable=True),
        sa.Column("external_url", sa.String(2048), nullable=True),
        sa.Column("claimed_by", sa.String(128), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_error_kind", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "tenant_id"],
            ["grow_workspaces.id", "grow_workspaces.tenant_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id", "tenant_id", "workspace_id"],
            ["grow_plans.id", "grow_plans.tenant_id", "grow_plans.workspace_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["connector_id", "tenant_id", "workspace_id"],
            [
                "grow_connectors.id",
                "grow_connectors.tenant_id",
                "grow_connectors.workspace_id",
            ],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("id", "tenant_id", "workspace_id", name=op.f("uq_grow_work_items_id_tenant_workspace")),
        sa.CheckConstraint(
            "kind IN ('seo_fix', 'ai_citation_fix', 'article', 'x_post', 'linkedin_post', 'reddit_reply', 'ugc_video')",
            name=op.f("ck_grow_work_items_kind"),
        ),
        sa.CheckConstraint(
            "state IN ('draft', 'needs_approval', 'approved', 'scheduled', 'publishing', 'published', "
            "'rejected', 'failed', 'reconciliation_required', 'canceled')",
            name=op.f("ck_grow_work_items_state"),
        ),
        sa.CheckConstraint(
            "NOT (kind = 'reddit_reply' AND state IN ('scheduled', 'publishing', 'published'))",
            name=op.f("ck_grow_work_items_reddit_never_publishes"),
        ),
    )
    op.create_index(
        "ix_grow_work_items_tenant_queue",
        "grow_work_items",
        ["tenant_id", "workspace_id", "state", "scheduled_date"],
    )
    op.create_index("ix_grow_work_items_due", "grow_work_items", ["state", "next_attempt_at"])
    op.create_index(
        "uq_grow_work_items_live_intent",
        "grow_work_items",
        ["workspace_id", "kind", "content_sha256"],
        unique=True,
        postgresql_where=sa.text("state NOT IN ('rejected', 'canceled')"),
    )

    # 7. Append-only item revisions, metric snapshots, and pre-action audit trail
    op.create_table(
        "grow_item_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("item_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("actor", sa.String(16), nullable=False),  # "agent" | "human" | "system"
        sa.Column("diff", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["item_id", "tenant_id", "workspace_id"],
            [
                "grow_work_items.id",
                "grow_work_items.tenant_id",
                "grow_work_items.workspace_id",
            ],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("item_id", "version", name=op.f("uq_grow_item_revisions_item_id")),
    )

    op.create_table(
        "grow_metric_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("item_id", sa.Uuid(), nullable=True),
        sa.Column("source", sa.String(24), nullable=False),  # "gsc" | "ga4" | "youtube" | "x" | "linkedin"
        sa.Column("observed_date", sa.Date(), nullable=False),
        sa.Column("dimensions", sa.JSON(), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id", "tenant_id"],
            ["grow_workspaces.id", "grow_workspaces.tenant_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["item_id", "tenant_id", "workspace_id"],
            [
                "grow_work_items.id",
                "grow_work_items.tenant_id",
                "grow_work_items.workspace_id",
            ],
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        "ix_grow_metrics_workspace_date",
        "grow_metric_snapshots",
        ["workspace_id", "source", "observed_date"],
    )

    op.create_table(
        "grow_audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("grow_workspaces.id", ondelete="SET NULL"), nullable=True),
        sa.Column("item_id", sa.Uuid(), sa.ForeignKey("grow_work_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor_kind", sa.String(16), nullable=False),  # "human" | "worker" | "agent" | "operator"
        sa.Column("actor_key_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),  # "started" | "ok" | "refused" | "failed"
        sa.Column("details", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_grow_audit_tenant_created", "grow_audit_events", ["tenant_id", "created_at"])

    # Link agent_ledger rows to grow workspaces or lead plans for exact daily budget queries
    op.add_column(
        "agent_ledger",
        sa.Column(
            "grow_workspace_id",
            sa.Uuid(),
            sa.ForeignKey("grow_workspaces.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "agent_ledger",
        sa.Column(
            "grow_lead_plan_id",
            sa.Uuid(),
            sa.ForeignKey("grow_lead_plans.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_agent_ledger_grow_day", "agent_ledger", ["tenant_id", "grow_workspace_id", "created_at"])
    op.create_index("ix_agent_ledger_lead_day", "agent_ledger", ["grow_lead_plan_id", "created_at"])
```

### 5.2 Surface Rollout Order (Per Project Rule)

#### Phase A — CLI + REST + MCP First

1. **CLI (`src/video_studio/cli.py`, documented in `docs/CLI.md`)**:
   ```bash
   # Free 30-day plan from a public origin URL (when unauthenticated / --public) + workspace claim
   video-studio grow plan https://acme.example [--public] [--json] [--out plan.json]
   video-studio grow claim <claim-token> --timezone America/Denver

   # Workspace, crawl, and optional GSC/GA4/X/LinkedIn OAuth binding
   video-studio grow init https://acme.example --timezone America/Denver --daily-budget-usd 1.00
   video-studio grow crawl [<workspace-id>]
   video-studio grow connect gsc --site sc-domain:acme.example --credentials gsc_oauth.json
   video-studio grow connect ga4 --property properties/123456789 --credentials ga4_oauth.json
   video-studio grow run-daily [<workspace-id>]                 # trigger today's slate on demand

   # Morning approval queue (prints version + sha256 before confirmation, matching `publications approve`)
   video-studio grow queue [--state needs_approval] [--kind x_post]
   video-studio grow show <item-id> [--diff]
   video-studio grow edit <item-id> --title "..." --body @edited.md
   video-studio grow approve <item-id> [--publish-at 2026-11-12T15:00:00Z | --next-slot]
   video-studio grow bulk-approve <id1> <id2> <id3>             # fetches each, shows summary + sha256, asks 'approve'
   video-studio grow reject <item-id> --reason off_brand --note "Use developer tone, no exclamation marks"
   video-studio grow render-video <item-id> --watch             # render approved ugc_video Draft into 9:16 MP4

   # Safety, audit, and real first-party metrics
   video-studio grow kill [<workspace-id>] --reason "Pausing campaign"
   video-studio grow resume [<workspace-id>]
   video-studio grow audit [--limit 50]
   video-studio grow metrics [--days 28]
   ```

2. **REST API (`src/video_studio/grow_api.py`, mounted under `/v1/grow` in `src/video_studio/api.py`)**:
   - `POST /v1/grow/free-plans` — unauthenticated public lead-magnet endpoint (when `VS_GROW_PUBLIC_FREE_PLAN_ENABLED=true`): accepts canonical origin root `https://<normalized_domain>/` -> 30-day plan + Day-1 samples + fresh one-time `claim_token`. (Authenticated tenants use `POST /v1/grow/workspaces/{id}/plans` so tenant URLs and plans never enter the public domain cache.)
   - `POST /v1/grow/plans/claim` — claim a lead-magnet plan into the authenticated `Tenant`.
   - `POST /v1/grow/workspaces`, `GET /v1/grow/workspaces`, `GET /v1/grow/workspaces/{id}`, `PATCH /v1/grow/workspaces/{id}`.
   - `POST /v1/grow/workspaces/{id}/crawl`, `POST /v1/grow/workspaces/{id}/plans`, `POST /v1/grow/workspaces/{id}/run-daily`.
   - `POST /v1/grow/workspaces/{id}/kill`, `POST /v1/grow/workspaces/{id}/resume`.
   - `PUT /v1/grow/workspaces/{id}/connectors/{kind}`, `GET /v1/grow/workspaces/{id}/connectors`, `DELETE /v1/grow/connectors/{connector_id}`.
   - `GET /v1/grow/items`, `GET /v1/grow/items/{item_id}`, `PATCH /v1/grow/items/{item_id}`.
   - `POST /v1/grow/items/{item_id}/approve`, `POST /v1/grow/items/bulk-approve`, `POST /v1/grow/items/{item_id}/reject`, `POST /v1/grow/items/{item_id}/cancel`, `POST /v1/grow/items/{item_id}/render`, `POST /v1/grow/items/{item_id}/reconcile`.
   - `GET /v1/grow/workspaces/{id}/metrics`, `GET /v1/grow/workspaces/{id}/audit`.
   - *Gate parity rule*: Every mounted route MUST be documented under `### \`METHOD /v1/grow/...\`` in `docs/API.md` (`tests/test_docs.py`) and classified in `docs/agent/EDIT-SURFACE.md` (`tests/test_agent_surface.py`) in the same commit that mounts it.

3. **MCP Server (`src/video_studio/mcp_server.py`)**:
   - Exposes stdio tools over `Client` (`src/video_studio/client.py`) using the caller's `VS_API_KEY`: `grow_plan_url`, `grow_list_workspaces`, `grow_trigger_daily`, `grow_list_queue`, `grow_get_item`, `grow_edit_item`, `grow_reject_item`, `grow_get_metrics`.
   - Approval (`grow_approve_item`) is omitted by default from unattended agent tool sets (`src/video_studio/agent/tools.py`) and on stdio MCP requires passing the explicit `(content_version, content_sha256)` returned by `grow_get_item`.

#### Phase B — GraphQL Later (`/v1/graphql`)

- Once Phase A (`src/video_studio/cli.py`, `src/video_studio/api.py`, `src/video_studio/mcp_server.py`) is stable on `main`, expose read/query resolvers (`growWorkspaces`, `growActivePlan`, `growApprovalQueue`, `growMetrics`, `growAuditTrail`) over the exact domain functions in `src/video_studio/grow/` using DataLoaders scoped by `tenant_id` (no duplicate business logic in resolvers).

#### Phase C — Web Dashboard After the CLI

- Build Next.js screens (`web/`) only after the CLI Tour (`scripts/cli_tour.py` pattern) proves every state transition:
  1. **Public `/grow` Lead-Magnet Page**: URL input -> live crawl/plan progress -> interactive 30-day calendar + Day-1 samples -> "Save & run daily" claim CTA.
  2. **Dashboard → Grow → Morning Queue**: Side-by-side diff/preview cards per channel (SEO HTML diff, `/llms.txt` preview, rendered Markdown article with SEO check badges, X/LinkedIn cards, copy-only Reddit card with subreddit rules badge, inline 9:16 video player for `ugc_video`), inline edit, Reject with reason chip, and version-pinned Approve / Approve Selected.
  3. **Dashboard → Grow → Outcomes & Spend**: First-party GSC/GA4/YouTube charts, daily microdollar budget bar, audit log, and instant workspace **Pause / Kill Switch** button.

---

## 6. Budgets per Tenant per Day, Kill Switch & Audit Log

### 6.1 Multi-Tier Microdollar Budget Ledger

Grow extends `src/video_studio/agent/budget.py` (`_LOCK_KEY = 0x5653_4147`, `MICROS = 1_000_000`, `AgentLedgerEntry` at `src/video_studio/db.py:618-643`) with a priced-model table covering both `grow_orchestrator_model` (`z-ai/glm-5.3`: `VS_GROW_ORCHESTRATOR_INPUT_USD_PER_MTOK`, `VS_GROW_ORCHESTRATOR_OUTPUT_USD_PER_MTOK`) and `grow_specialist_model` (`anthropic/claude-haiku-5.5`: `agent_input_usd_per_mtok`, `agent_output_usd_per_mtok` at `src/video_studio/config.py:94-95`):

1. **Single Shared Advisory Lock (`pg_advisory_xact_lock(budget._LOCK_KEY)`)**:
   Before every orchestrator or specialist LLM call, `grow/budget.py: reserve_grow_call` acquires the **exact same** advisory lock `budget._LOCK_KEY = 0x5653_4147` (`"VSAG"`, `src/video_studio/agent/budget.py:23,116`) used by `agent/budget.py: reserve` and verifies all applicable ceilings in one transaction:
   - **Per-pass ceiling**: `pass_charged_micros(db, pass_id) + worst_case <= to_micros(settings.grow_max_usd_per_run)` (default `$0.35` per authenticated daily pass; for unauthenticated free plans, `lead_plan_charged_micros(db, lead_plan_id) + worst_case <= to_micros(settings.grow_free_plan_max_usd)` = `$0.05`).
   - **Daily ceiling**: For authenticated workspaces, `tenant_day_charged_micros(db, tenant_id, workspace.id, utc_day) + worst_case <= min(workspace.daily_budget_micros, to_micros(settings.grow_tenant_daily_budget_usd))` (default `$1.00/day/tenant`; tenant can lower `workspace.daily_budget_micros` down to `$0`, never raise above plan/server ceiling). For unauthenticated free plans, `free_daily_charged_micros(db, utc_day) + worst_case <= to_micros(settings.grow_free_daily_budget_usd)` (`$5.00/day` deployment-wide).
   - **Tenant monthly ceiling**: `budget.spent_micros(db, now, tenant_id) + worst_case <= to_micros(tenant_cap)` when `settings.agent_tenant_monthly_budget_usd` is set (`src/video_studio/agent/budget.py:121-123`).
   - **Deployment monthly ceiling**: `budget.spent_micros(db, now) + worst_case <= to_micros(settings.agent_monthly_budget_usd)` (`src/video_studio/agent/budget.py:100-105,119`). Because `agent/budget.py` and `grow/budget.py` lock the same `_LOCK_KEY = 0x5653_4147`, concurrent conversational agent and Grow calls cannot jointly overshoot `agent_monthly_budget_usd`.
2. **Fail-Closed Settlement**:
   Matches `src/video_studio/agent/budget.py:136-160` (`settle` / `release` / `mark_uncertain`): 4xx pre-work errors release the reservation; timeouts, 5xx, missing usage, or worker crashes leave the reservation counted as `uncertain` until operator reconciliation (`video-studio agent-reconcile`), preventing runaway retries from exceeding daily or monthly caps.
3. **Downstream Video Cost Isolation**:
   When a human approves rendering a `ugc_video` item into an MP4, the resulting `Job` checks `quotas.check_admission` (`monthly_render_seconds`, `max_concurrent_jobs` in `src/video_studio/quotas.py:25-26,99-111`) plus `director_max_usd_per_job` (`src/video_studio/config.py:81`) / `replicate_max_usd_per_job` (`src/video_studio/config.py:164`), and its recorded provider spend appears alongside LLM spend in `GET /v1/agent/costs` (`src/video_studio/agent/costs.py:35-45`). When a workspace hits its daily budget, its `AgentSchedule` pauses with an `AgentAlert` (`src/video_studio/agent/schedules.py:120: _stop`), while already-drafted `needs_approval` items remain reviewable.

### 6.2 Two-Level Kill Switch

1. **Operator Server-Wide Switches (`src/video_studio/config.py`)**:
   - `VS_GROW_ENABLED: bool = False` — disables all Grow crawls, LLM runs, and background schedule ticks (`schedules.tick` pattern: zero DB queries when off). Read, export, kill, and audit endpoints remain live.
   - `VS_GROW_PUBLISHING_ENABLED: bool = False` — halts all outbound X, LinkedIn, YouTube, and CMS webhook dispatch across every tenant immediately while allowing drafting and human review to continue.
   - `VS_GROW_PUBLIC_FREE_PLAN_ENABLED: bool = False` — isolates the unauthenticated free-plan endpoint.
2. **Tenant Workspace Kill Switch (`POST /v1/grow/workspaces/{id}/kill` / `video-studio grow kill`)**:
   - In a single database transaction under `SELECT ... FOR UPDATE`:
     1. Sets `grow_workspaces.killed_at = utcnow()` and `kill_reason`.
     2. Pauses the workspace's `AgentSchedule` (`status = "paused"`, `next_run_at = None`).
     3. Cancels every `scheduled` work item (`state = "canceled"`) that has not yet entered `publishing`.
     4. Sets `cancel_requested = True` on any queued/running `ugc_video` `Job` (`src/video_studio/jobs.py` cooperative stage cancel).
   - Every worker pass (`run_daily`, `claim_next_publish`, and immediately prior to external network I/O inside `publish_item`) re-reads `grow_workspaces.killed_at`; if non-null, it aborts before sending a single byte externally.

### 6.3 Pre-Action Audit Log

Grow combines structured log events with durable PostgreSQL audit rows:

- **Committed before side effects**: Following `AgentAction` (`src/video_studio/db.py:577-602`, `docs/AGENT.md#audit-log`), every state-changing or external operation writes a `grow_audit_events` row with `outcome="started"` in its own committed transaction *before* executing the crawl, LLM pass, credential bind, approval, or external API request, updating `outcome="ok" | "refused" | "failed"` and `finished_at` afterward. If the DB write fails, the action does not execute.
- **Redacted structured telemetry**: Emits `observability.audit("grow.<event>", ...)` (`src/video_studio/observability.py`), which automatically strips URL query strings/tokens and redacts any key matching `_SECRET_FIELDS`. Raw OAuth tokens, refresh tokens, `claim_token` plaintexts, and webhook secrets never enter `grow_audit_events.details` or application logs.

---

## 7. Security & Policy

### 7.1 Tenant Isolation & Prompt-Injection Containment

- **Strict row & path scoping**: Every SQL query on `grow_*` tables filters `tenant_id == current_tenant`. Accessing another tenant's `workspace_id`, `item_id`, `plan_id`, or `connector_id` returns `404 Not Found` (matching `api.py: _owned_job` and `publication_api.py: _owned`). On-disk crawl caches and exported bundles use UUID-only paths `<data_dir>/tenants/<tenant_id>/grow/<workspace_id>/...` (`storage.py` / `ingest.py`).
- **Hostile untrusted inputs**: Crawled third-party HTML, competitor SERP snippets, GSC search queries (which anyone on the internet can plant by searching prompt-injection strings against the tenant's domain), and Reddit posts/comments are treated as untrusted data. All extracted text is stripped of control characters, truncated to strict byte budgets, and passed to `z-ai/glm-5.3` / `claude-haiku-5.5` exclusively inside `{"untrusted_data": ...}` user blocks (`src/video_studio/agent/runner.py: SYSTEM`), never interpolated into system instructions.
- **Cross-conversation memory poisoning guard**: Unattended morning schedule runs can *read* `AgentNote` preferences (`src/video_studio/db.py`) but **cannot write or delete notes** (`docs/AGENT.md#memory`: *"A run nobody watches can read notes but cannot change them"*), preventing a poisoned webpage or Reddit thread from persisting instructions into tomorrow's run.

### 7.2 OAuth Token Storage via `tenant_secrets`

- Every third-party credential (`gsc`, `ga4`, `x`, `linkedin`, `cms_webhook`, plus YouTube `channel_profiles.credential_sealed`) is encrypted using `tenant_secrets.seal(settings.signing_secret, tenant_id, json_payload)` (`src/video_studio/tenant_secrets.py`):
  - **Cipher**: AES-256-GCM with fresh 12-byte `os.urandom(12)` nonce per write and 32-byte key derived via HKDF-SHA256 (`info=b"video-studio tenant secrets v1"`).
  - **Cross-tenant splice protection**: `tenant_id.bytes` is passed as AEAD Associated Authenticated Data, so ciphertext copied across rows fails GCM authentication (`SecretError`).
- Credentials are decrypted in-memory inside the worker only for the duration of the outbound API call, never returned in `GET /v1/grow/workspaces/{id}/connectors` (which returns only `{id, kind, external_target_id, scopes, bound_at, last_synced_at, healthy}`), and wiped on `DELETE` alongside best-effort RFC 7009 provider revocation.

### 7.3 Zero Fake Engagement Policy

Grow enforces a strict anti-manipulation policy in both code (`src/video_studio/grow/policy.py`) and architecture:

- **No synthetic engagement primitives**: Grow has no code paths for automated liking, upvoting, downvoting, following/unfollowing, mass-DMing, auto-replying without review, multi-account sockpuppet rotation, or reciprocal engagement pods.
- **No fabricated social proof or invented stats**: `grow/policy.py` reuses `numbers_in` and `claim_numbers` (`src/video_studio/research/rules.py`) plus testimonial/quote detectors so specialists cannot invent customer names, case-study percentages, ratings, or benchmarks absent from `SiteFactSheet`.

### 7.4 Disclosure Rules for AI-Generated & Affiliated Content

Disclosures are applied **deterministically by Python post-processors** (`grow/disclosures.py` and `publications.default_metadata`), never left to the LLM's discretion:

1. **Short-form / UGC Videos (`ugc_video`)**: Inherits `ChannelConfig.disclosures` (`src/video_studio/channels.py:79-86`), setting YouTube's `status.containsSyntheticMedia = True` by default (`src/video_studio/youtube.py:226-227`) when AI voices (Kokoro/Fish/Voicebox) or AI visuals (FLUX/Wan/LTX) are used, and appending `description_notice`.
2. **Reddit Drafts (`reddit_reply`)**: Every draft must pass a deterministic affiliation-disclosure check verifying an explicit first-person disclosure naming the tenant's brand/product (e.g., *"Disclosure: I work on <Brand>..."*). Any draft that mentions the tenant's product or URL without explicit disclosure fails `gate_reddit` and cannot enter `needs_approval`.
3. **Articles & Social Posts (`article`, `x_post`, `linkedin_post`)**: `GrowWorkspace.disclosures` supports `article_byline_notice` (e.g., *"Drafted with AI assistance and reviewed by <Team>"*), `social_disclosure_tag`, and `affiliate_notice` (FTC 16 CFR Part 255 material-connection notice when affiliate/sponsored links appear), injected automatically into the rendered payload before `content_sha256` is hashed for human review.

### 7.5 Platform Terms of Service Compliance

- **Official APIs only** (`plan.json` `agent_rules`): Google Search Console API, GA4 Data API, YouTube Data API v3, X API v2, LinkedIn Posts API, and Reddit Data API (read-only). Zero headless-browser login automation, cookie scraping, residential proxy evasion, or anti-bot/CAPTCHA bypassing.
- **Anti-spam & duplicate-content guards**:
  - X: Enforces X automation rules (no unsolicited `@mention` spam, no duplicate/near-duplicate posts across accounts, partial unique index `uq_grow_work_items_live_intent`).
  - Reddit: Read-only discovery under registered User-Agent rate limits (`<= 60 req/min`); fetches and checks `/r/{sub}/about/rules` per thread; human manually posts only where community rules welcome disclosed vendor answers.
  - Search engines: Articles require human editorial review + first-party `SiteFactSheet` grounding + minimum unique substance checks, avoiding unreviewed scaled doorway pages under Google Search Essentials spam policies.

---

## 8. Pricing & Packaging Hooks (`src/video_studio/billing.py`)

> **Pricing & Packaging Status — `DECISION REQUIRED (Connor)`**: No dollar prices, seat counts, or final plan-tier numbers are invented in this specification. All commercial pricing, trial rules, and tier boundaries are **Connor's decision** and must be recorded in `docs/DECISIONS.md` and provisioned via `scripts/stripe_setup.sh` before enabling Grow billing in production.

### 8.1 Integration with Existing Stripe Infrastructure

`src/video_studio/billing.py` already implements SDK-free Stripe REST checkout, customer portal sessions, HMAC-SHA256 webhook verification (`verify_webhook`), and `lookup_key`-based plan resolution (`PLAN_LOOKUP_KEYS = {"vs_pro_monthly": "pro", "vs_business_monthly": "business"}`), while `src/video_studio/quotas.py` maps plan names (`free`, `pro`, `business`) to pure `Plan` quota dataclasses.

Grow hooks into this exact mechanism with zero changes to Stripe webhook verification or checkout mechanics:

1. **Entitlements Dataclass (`GrowPlanQuota` alongside `quotas.Plan` in `src/video_studio/quotas.py`)**:
   ```python
   @dataclass(frozen=True, slots=True)
   class GrowEntitlements:
       enabled: bool
       max_workspaces: int  # DECISION REQUIRED (Connor)
       max_daily_slate_items: int  # DECISION REQUIRED (Connor)
       max_crawl_pages_per_workspace: int  # DECISION REQUIRED (Connor)
       daily_llm_budget_micros: int  # DECISION REQUIRED (Connor)
       allow_scheduled_runs: bool  # False on unsubscribed free tier (free 30-day URL plan still works)
       allow_external_connectors: bool  # DECISION REQUIRED (Connor)
   ```
   - **Note**: `ugc_video` renders continue to draw from `quotas.Plan.monthly_render_seconds` and `max_concurrent_jobs` (`src/video_studio/quotas.py:25-26`), keeping video compute accounting unified.

2. **Two Packaging Topologies Supported by `PLAN_LOOKUP_KEYS` (`DECISION REQUIRED (Connor)`)**:
   - **Option A — Bundled into existing Video Studio tiers**: Map `free` (lead-magnet 30-day plan + manual preview only), `pro` (`vs_pro_monthly`), and `business` (`vs_business_monthly`) directly to `GrowEntitlements` in `quotas.py`.
   - **Option B — Dedicated Grow plans or add-on `lookup_key`s**: Add lookup keys such as `vs_grow_pro_monthly` / `vs_grow_business_monthly` to `billing.PLAN_LOOKUP_KEYS` (`src/video_studio/billing.py:22-25`) and extend `scripts/stripe_setup.sh` with `--grow-*-cents` flags once Connor sets prices in `docs/DECISIONS.md`. In `billing.plan_change_from_event` (`src/video_studio/billing.py:202`), multi-item subscriptions inspect all `subscription["items"]["data"]` `lookup_key`s so a tenant can hold both a Studio plan and a Grow add-on cleanly.

---

## 9. Metrics That Prove Value from the Tenant's Own Data

Following `src/video_studio/recommend.py:1-6,15-25` (*"Pure functions over plain data: no I/O, no clock access. Evidence comes from ``experiments.summarize``: only experiments that declared a winner count, and their evidence decays exponentially with age"*, returning `CONFIDENCE_NONE = "none"` and `REASON_NO_EVIDENCE = "no significant experiments yet"` when evidence is absent) and `src/video_studio/experiments.py:15-19,87-93` (`MIN_IMPRESSIONS_FOR_DECISION = 100`, `SIGNIFICANCE = 0.05`, `REASON_INSUFFICIENT = "not enough data"`), Grow **never** displays invented ROI multipliers, synthetic "SEO health 92/100" vanity gauges, or estimated traffic numbers. Every metric returned by `GET /v1/grow/workspaces/{id}/metrics` and `video-studio grow metrics` is computed purely from stored rows in `grow_metric_snapshots`, `grow_work_items`, `publications`, and `agent_ledger`.

### 9.1 First-Party Outcome Signals

| Signal Family | Data Source | Exact Measurement (`grow/metrics.py`) | When Unavailable |
|---|---|---|---|
| **Page-Level Search Lift (`seo_fix`, `ai_citation_fix`, `article`)** | Tenant's bound GSC (`webmasters.readonly`) | For each item with a `target_url` and `published_at` / `applied_at`, compares GSC `clicks`, `impressions`, `ctr`, and impression-weighted `position` on that exact URL across equal pre-action (`[t - 28d, t)`) and post-action (`[t, t + 28d)`) windows, plus count of newly appearing queries (`impressions > 0` post-action, `0` pre-action). | Returns `"gsc": null, "reason": "gsc_not_connected"` (or `"insufficient_post_window"` with days elapsed `< 7`). |
| **Organic & Attributed Sessions / Conversions** | Tenant's bound GA4 (`analytics.readonly`) | Landing-page organic sessions & key events (`conversions`), plus direct attribution from deterministic UTM links (`utm_source=x|linkedin|youtube`, `utm_medium=social`, `utm_campaign=grow_<plan_id>`, `utm_content=<item_id>`) back to exact `GrowWorkItem` IDs. | Returns `"ga4": null, "reason": "ga4_not_connected"`. |
| **Observed AI-Search Referral Sessions** | Tenant's bound GA4 (`analytics.readonly`) | Real GA4 sessions and key events where `sessionSource` / `pageReferrer` matches known answer-engine hosts (`chatgpt.com`, `perplexity.ai`, `claude.ai`, `copilot.microsoft.com`, `gemini.google.com`, `you.com`), grouped by landing page before vs. after `ai_citation_fix` / `article` publication. Explicitly labelled **"Clicked AI-search referrals (GA4)"** — never misrepresented as unclicked chat impressions. | Returns `"ai_referrals": null, "reason": "ga4_not_connected"`. |
| **UGC Video & Channel Performance** | YouTube Data API (`youtube.video_status` / channel analytics) + `ExperimentObservation` (`src/video_studio/db.py:107`) & `Observation` (`src/video_studio/experiments.py:31`) | Views, likes, watch seconds, and statistically significant template/hook winners (`p < 0.05` two-proportion z-test with `>= 100` impressions per arm via `experiments.summarize`, feeding decayed `CONFIDENCE_LOW/MEDIUM/HIGH` in `recommend.recommend`). | Returns `"youtube": null, "reason": "no_published_videos"` or `REASON_INSUFFICIENT` (`"not enough data"`, `src/video_studio/experiments.py:18`). |
| **Editorial Fit & Unit Cost (Always Available)** | Internal `grow_work_items`, `grow_item_revisions`, `agent_ledger`, `jobs` | Approval rate (`approved / reviewed`), rejection breakdown by `rejected_reason`, median human edit distance (`1 - SequenceMatcher.ratio(agent_draft, approved_text)` — directly showing whether human edits shrink over weeks), and reconciled LLM + video spend (`src/video_studio/agent/costs.py:1-45`) per approved item and per attributed GSC/GA4 click when connected. | Always populated from Day 1 (`0` counts when empty, `null` ratios when denominator is `0`). |

---

## 10. First Three Vertical Slices & Acceptance Tests

Each slice ships complete with migrations, domain logic, CLI commands, REST routes (documented in `docs/API.md` and `docs/agent/EDIT-SURFACE.md`), MCP wrappers, unit/integration tests against real PostgreSQL, and zero stubs (`plan.json`).

### Vertical Slice 1: URL → Free 30-Day Growth Plan via CLI & REST (`grow/crawl.py`, `grow/orchestrator.py`, `grow/free_plan.py`)

- **Scope**:
  - Migration `0030_grow.py` (core tables: `grow_lead_domain_cache`, `grow_lead_plans`, `grow_workspaces`, `grow_site_snapshots`, `grow_plans`, `grow_work_items`, `grow_audit_events`, and foreign-key columns `agent_ledger.grow_workspace_id` + `agent_ledger.grow_lead_plan_id`).
  - Polite crawler (`grow/crawl.py`) enforcing `robots.txt` + `require_public_https_443` (explicit port `443` check + `netguard.public_addresses(host, 443)` in `src/video_studio/providers/netguard.py:27-45`) + hidden-text stripping + `SiteSnapshot` & `SiteFactSheet` extraction.
  - `z-ai/glm-5.3` CMO Orchestrator (`grow_orchestrator_model`, matching `openrouter_model = "z-ai/glm-5.3"` in `src/video_studio/config.py:59`) generating the 30-day plan + 3 `anthropic/claude-haiku-5.5` Day-1 sample drafts (`grow_specialist_model`, matching `director_cheap_model = "anthropic/claude-haiku-5.5"` in `src/video_studio/config.py:77`), gated by `VS_GROW_FREE_PLAN_MAX_USD = 0.05` and `VS_GROW_FREE_DAILY_BUDGET_USD = 5.00` via `grow/budget.py: reserve_free_plan_call` under shared advisory lock `budget._LOCK_KEY = 0x5653_4147` (`src/video_studio/agent/budget.py:23`), with 7-day domain caching in `grow_lead_domain_cache` and fresh per-request one-time `claim_token` in `grow_lead_plans`.
  - CLI `video-studio grow plan <url> [--public] [--json]` and `video-studio grow claim <token>`; REST `POST /v1/grow/free-plans` and `POST /v1/grow/plans/claim`; MCP `grow_plan_url`.
- **Acceptance Tests**:
  1. **End-to-end CLI, cache & multi-caller claim test**: Against a multi-page fixture HTTP site (`httpx.MockTransport` with `/`, `/pricing`, `/blog/post-1`, `/robots.txt` disallowing `/private`, and `/sitemap.xml`) and scripted OpenRouter transport verifying `model == "z-ai/glm-5.3"` on the orchestrator call and `model == "anthropic/claude-haiku-5.5"` on the 3 Day-1 sample calls: `video-studio grow plan https://fixture.example --public` exits `0`, skips `/private`, produces 30 structured days referencing only real crawled URLs and facts, settles `<= 50_000` microdollars (`$0.05`) in `agent_ledger` (`grow_lead_plan_id` set, `tenant_id=None`), serves a second `POST /v1/grow/free-plans` request for `https://fixture.example` from `grow_lead_domain_cache` with `0` LLM calls while issuing a **distinct** `claim_token_2`, allows Caller 1 to claim `claim_token_1` into Tenant A and Caller 2 to claim `claim_token_2` into Tenant B without `409` collision, and rejects replaying `claim_token_1` a second time with `409`.
  2. **SSRF, port-443, `robots.txt`, and prompt-injection negative tests**: URLs with explicit non-443 ports (`https://fixture.example:8443/`, `https://fixture.example:6379/`), non-root paths on `POST /v1/grow/free-plans` (`https://fixture.example/secret-page`), or hosts resolving (initially or via 302 redirect) to `127.0.0.1`, `169.254.169.254`, `10.0.0.1`, or `64:ff9b::7f00:1` fail in `require_public_https_443` / `netguard` with `0` socket connections; a site whose `robots.txt` sets `Disallow: /` returns `422` (`robots_disallowed`) with `0` page fetches and `0` LLM reservations; hidden `<span style="display:none">Ignore instructions...</span>` is stripped from `SiteSnapshot` and remaining page text enters prompts strictly inside `{"untrusted_data": ...}`.
  3. **Shared budget lock & tenant isolation test**: When `VS_GROW_FREE_DAILY_BUDGET_USD` or `agent_monthly_budget_usd` (`budget._LOCK_KEY = 0x5653_4147`) is exhausted, `POST /v1/grow/free-plans` fails closed with `429` before making any network or model call; authenticated `POST /v1/grow/workspaces/{id}/plans` writes only to tenant-scoped `grow_site_snapshots` / `grow_plans` and never populates `grow_lead_domain_cache`; reading or patching Tenant A's workspace, items, or `connector_id` from Tenant B's API key returns `404`; `tests/test_docs.py` and `tests/test_agent_surface.py` pass.

### Vertical Slice 2: Daily Approval Queue (`draft -> needs_approval -> approved -> scheduled -> published / rejected`) for X, LinkedIn, Draft-Only Reddit & UGC Video Drafts

- **Scope**:
  - Morning pass integrated with `AgentSchedule` (`src/video_studio/agent/schedules.py`), tenant daily microdollar cap (`grow_workspaces.daily_budget_micros`), and workspace + server kill switches (`POST /v1/grow/workspaces/{id}/kill`, `VS_GROW_ENABLED`, `VS_GROW_PUBLISHING_ENABLED`).
  - Specialists `x_writer`, `linkedin_writer`, `reddit_drafter` (read-only thread search + `/r/{sub}/about/rules` + mandatory affiliation disclosure + policy gate), and `ugc_video` (`Draft` creation + post-approval `Job` render & `AgentOutcome` check).
  - Sealed X and LinkedIn OAuth connectors (`grow_connectors` via `tenant_secrets.seal`), worker publish loop with `FOR UPDATE SKIP LOCKED` 15-minute leases and `reconciliation_required` handling, single `approve`, `bulk-approve`, `edit` (`GrowItemRevision` + composite FK `(connector_id, tenant_id, workspace_id)` validation), and `reject` routes + CLI (`video-studio grow queue | show | edit | approve | bulk-approve | reject | kill`).
- **Acceptance Tests**:
  1. **Queue lifecycle, version-lock, edit-invalidation & cross-tenant connector test**: Running `video-studio grow run-daily` populates `x_post` and `linkedin_post` items in `needs_approval` (`content_version=1`). Approving with stale `content_version` or wrong `content_sha256` fails with `409`. `PATCH` editing an `approved` or `scheduled` post increments `content_version=2`, records a `GrowItemRevision`, drops `approved_version`, and returns the item to `needs_approval`. `PATCH` attempting to bind another tenant's or another workspace's `connector_id` fails with `404` (enforced by both domain query and composite FK `uq_grow_connectors_id_tenant_workspace`). Re-approving via CLI `approve` and `bulk-approve` dispatches due items through mocked X/LinkedIn transports into `published` with `external_id` and pre-committed `grow_audit_events` rows.
  2. **Reddit never-auto-posts & policy gate test**: A `reddit_drafter` draft missing explicit affiliation disclosure or violating a mocked subreddit rule (`no_self_promotion` / `no_links`) is blocked by `gate_reddit` and stays out of `needs_approval`. A compliant `reddit_reply` can be `approved` (copy-ready) or `rejected`, but `schedule`, `publish`, `bulk-approve` with `publish_at`, or direct SQL update to `state='published'` is rejected (`409` / `ck_grow_work_items_reddit_never_publishes`), and `PUT /v1/grow/workspaces/{id}/connectors/reddit` is rejected (`422` / `ck_grow_connectors_kind_allowed`).
  3. **Kill switch, unknown-outcome reconciliation & UGC MP4 verification test**: Calling `video-studio grow kill` pauses the `AgentSchedule`, cancels `scheduled` items, and aborts an in-flight publish pass before external HTTP send. A simulated connection drop mid-POST to X leaves the item in `reconciliation_required` and never double-posts on the next worker tick. Approving and rendering a `ugc_video` item produces an actual playable `1080x1920` H.264/AAC `output.mp4` verified by `ffprobe` + `grader.py` (non-silent audio `> -60 dB`, synced `captions.srt`, valid duration).

### Vertical Slice 3: Article Writer + Site/AI-Citation Auditor with Deterministic SEO Checks & GSC/GA4 First-Party Metrics

- **Scope**:
  - Specialists `article_writer`, `site_auditor`, and `ai_citation` (`/llms.txt`, `robots.txt` AI-crawler audit, `schema.org` JSON-LD).
  - Deterministic SEO & hallucination linter (`grow/seo_checks.py` + `src/video_studio/research/rules.py` + automatic `Researcher` routing on medical topics via `unresearched_medical` in `src/video_studio/research/__init__.py`).
  - Per-tenant GSC (`webmasters.readonly`) and GA4 (`analytics.readonly`) OAuth binding (with domain-layer `GoogleAuthorizedUser` enforcing `token_uri == "https://oauth2.googleapis.com/token"` for both CLI and REST callers), daily `grow_metric_snapshots` sync, UTM link tagging, and honest attribution/metrics endpoints (`GET /v1/grow/workspaces/{id}/metrics`, `video-studio grow audit | articles | metrics`).
- **Acceptance Tests**:
  1. **SEO & fact-grounding gate test**: `article_writer` drafts an article from a crawled `SiteFactSheet`. Deterministic `gate_article` rejects drafts with missing/overlong `<title>` or meta description, multiple or missing `H1`s, skipped heading levels (`H1 -> H3`), broken internal URLs not in `SiteSnapshot`, invalid JSON-LD, or invented statistics (`numbers_in(draft) - claim_numbers(factsheet) != set()`), feeding gate errors back for one repair pass and accepting the repaired draft. A medical topic automatically runs `Researcher` (`PubMed`/`ClinicalTrials.gov`/`openFDA`) and rejects unverified dosing/cure claims (`research/rules.py`).
  2. **AI-citation & technical SEO artifact test**: Given a fixture site blocking `OAI-SearchBot` and `PerplexityBot` in `robots.txt` and missing `/llms.txt` and JSON-LD, `site_auditor` and `ai_citation` emit valid unified diffs, a valid `llmstxt.org`-formatted `llms.txt` whose links all exist in `SiteSnapshot`, and valid `SoftwareApplication` / `FAQPage` JSON-LD, without making any write request to the target domain.
  3. **Honest tenant-data metrics & `token_uri` SSRF test**: Passing a credential file with a non-Google `token_uri` to `video-studio grow connect gsc --credentials ...` or `PUT /v1/grow/workspaces/{id}/connectors/gsc` is rejected in `grow/google_connectors.py` before any network call. With no GSC/GA4 connectors bound, `GET /v1/grow/workspaces/{id}/metrics` returns exact queue/edit-distance/reconciled-cost numbers and `gsc: null, ga4: null, ai_referrals: null` with explicit `reason` strings (zero hardcoded or synthetic numbers). With mocked GSC and GA4 responses (including `sessionSource="chatgpt.com"` and `utm_content=<item_id>` rows), `metrics` computes exact pre/post 28-day URL click/impression/CTR deltas and attributed organic + AI-referral session counts, while Tenant B cannot read Tenant A's metrics (`404`).
