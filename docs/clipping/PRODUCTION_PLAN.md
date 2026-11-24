# Clipping product production plan

Owner directive: continue building the AIVIDIO clipping product toward production readiness, using bounded hourly development passes. Authorization originally began November 23, 2026, and was explicitly renewed November 24 at 13:43:30 America/Denver for a further 24 hours. This document defines the release bar; it is not a claim that the product has passed it.

## Product

Customers supply recordings they own or are licensed to edit. The product creates coherent captioned vertical clips, provides previews and downloads, and makes paid usage limits clear before expensive work starts. Our own demonstration clips can advertise the product through destination-appropriate descriptions, profile links, and related demonstrations. Customer promotional branding and descriptions must be explicit settings.

Use the integrated Studio engine in `src/video_studio/studio/` and the existing dashboard. Do not introduce a parallel clipping engine, upload API, billing ledger, or publishing service. Selection scores are editing heuristics, not predictions of views or revenue.

## Current contract

1. Upload through the existing resumable `/v1/uploads` flow.
2. Create `/v1/studio/projects` with the completed `upload_id`, canonical name and a durable tenant-scoped `Idempotency-Key` persisted before the request. Replay the same key and body after an ambiguous response.
3. Queue `/v1/studio/projects/{id}/transcribe` with a stable idempotency key and poll the returned job.
4. Queue `/v1/studio/projects/{id}/clips` with count, duration bounds, and caption style; poll its job.
5. Read `result.clips` and `/v1/jobs/{id}/files`. A single bundle job contains multiple MP4 files and `clips.json`.

Preserve filenames when sorting by score. Signed media links expire and must be refreshed through authenticated job APIs. All resources remain tenant scoped. Browser state must never contain an API key.

The initial dashboard orchestrates these stages while open and resumes from saved project/job identifiers. Full unattended completion requires a later server-owned workflow; do not represent browser orchestration as that workflow.

## Implementation order

| Priority | Work | Evidence required |
| --- | --- | --- |
| P0 | Upload, project creation, transcript job, clip job, previews and downloads | Positive browser journey, reload recovery, malformed inputs, failed jobs, expired media URLs |
| P0 | Protect source media during queued/running Studio jobs | PostgreSQL-backed deletion/TTL race tests, legacy queued-job coverage, purge regression |
| P0 | Enforce existing plan limits in API and worker | Free/paid boundary cases, retry/downgrade behavior, tenant isolation |
| P0 | Atomic source-minute/export accounting and quota reservation | Concurrent requests, retries, failures, cancellation and reservation release; no double billing |
| P0 | Server-owned durable workflow | Browser closure, worker crash/restart, bounded retries, idempotent stage transitions and recovery |
| P0 | Operational readiness | Exact-head local gate, migration check, object-storage lifecycle, worker monitoring, restore and rollback rehearsal |
| P1 | Explicit product attribution in descriptions and short captions | Opt-in/opt-out tests, escaping, destination length limits, existing customer metadata preserved |
| P1 | First-party conversion attribution | Per-clip campaign IDs and idempotent conversion events; report observable attribution limits |
| P1 | Trial and subscription presentation | Clear source-minute/export limits, upgrade/portal UI, test-mode checkout/webhook tests |
| P1 | Quality and accessibility | Caption readability/safe zones, audible audio, keyboard/mobile flow, clear failure recovery |

## Quotas and billing

Keep existing plan entitlements until a versioned entitlement change is implemented and verified. The launch proposal's trial and subscription prices are hypotheses, not live billing configuration. The current code reports media minutes and renders but does not yet prove atomic source-minute/export reservations across concurrent jobs. Do not label this complete because a duration guard passes.

`VS-05-002` retains its existing live-billing hold. Build and test checkout, webhook handling, usage summaries and upgrades with test configuration. Do not activate live prices or charge accounts in a development pass.

## Distribution and promotion

Use existing creator packaging and distribution code. Attribution must enter both the long description and short-form content at the packaging boundary and remain destination aware. For YouTube Shorts, external URLs in descriptions/comments are not a reliable clickable conversion path; provide a profile or related-demonstration call to action. Review current platform rules before release.

Public posting, paid provider calls and production deployment are separate operational actions. Development passes may prepare and test their configuration without executing them. Do not send outreach or messages to other people.

## Verification and release bar

- Run the repository's `scripts/gate.sh --web` requirements against the exact proposed commit. Do not post `local-gate=success` for a subset or for a different head.
- Run web unit tests and the clipping browser flow explicitly; the current gate does not include these automatically.
- Exercise the real API against PostgreSQL, including cross-tenant requests, source expiry/deletion, retries, cancellation and quota boundaries.
- Render at least one real MP4 through the API, verify H.264 video, AAC audio, 1080×1920 dimensions, duration within 150 ms of the requested timeline, non-silent audio, and caption frames. Retain reproducible fixture and measurement evidence.
- Synthetic or mocked transcription validates rendering and orchestration only. Verify the actual transcription provider separately before launch.
- Validate the supported production storage and worker topology, readiness/liveness checks, alerts, backup/restore and rollback.
- Obtain an independent review of the complete integration diff. A mergeable PR without required exact-head checks is not release ready.

Any unavailable gate remains a named blocker. Do not weaken tests, substitute SQLite for PostgreSQL semantics, remove required checks, or manufacture pass evidence.

## Integration discipline

Continue one integration branch, `feat/clipping-production-2026-11-23`, and its PR. Acquire the shared `connorodea/agent-delivery-control` lease `leases/video-studio` before source mutations or merges, with compare-and-swap updates and an expiry no longer than 45 minutes. Keep each scheduled pass at most 40 minutes, record evidence in `CURRENT.md`, and release/checkpoint the lease. Never overwrite another active lease.

Read `AGENTS.md`, `plan.json`, the current checkpoint, main and open PRs before selecting work. Reconcile overlap rather than copying standalone proposed modules wholesale. Keep at most two implementation lanes. Follow existing local-gate, no-GitHub-Actions and billing restrictions.

The renewed hard stop is November 25, 2026 at 13:43:30 America/Denver (20:43:30 UTC). Do not extend without a new explicit owner instruction. Each pass must finish by the earlier of its 40-minute cap, lease expiry, or this deadline. Checkpoint and release the lease on the final pass. Report actual shipped changes, remaining gates and operational holds; do not claim production readiness from elapsed time.
