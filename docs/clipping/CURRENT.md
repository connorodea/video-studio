# Clipping development checkpoint

Status: **in progress; not production ready, merged or deployed**.

- Task: `VS-07-003`; Todoist `6hqcWcccj9x97Q3C` in AIVIDIO - AI Video Automation.
- Branch: `feat/clipping-production-2026-11-23`.
- Draft integration PR: https://github.com/connorodea/video-studio/pull/325.
- First implementation commit: `13885062363a0537d041fea07a20386fd03b9d9e` (subsequent documentation commits do not alter tested application code).
- Starting main: `c245c01af7f71c971bc085d2788ea21d613907ed`.
- Plan: [PRODUCTION_PLAN.md](PRODUCTION_PLAN.md).
- Owner-authorized development window ends November 24, 2026 at 7:22 PM America/Denver (November 25 at 02:22 UTC).

## Current pass

Build the customer flow on the existing resumable upload and Studio APIs. Preserve the native one-bundle-job result rather than introducing the previously proposed child-job API. Add reload recovery, stable idempotency keys, scored clip cards and renewable signed downloads. Keep the normal generated-video and caption-upload flows intact.

Protect queued/running Studio source uploads against deletion and expiry, including jobs queued before the new source linkage. Ensure purging a Studio result does not erase its project's recording. Apply the account's existing per-clip duration limit at API and worker boundaries.

## Verification environment

The source is materialized from the exact starting main via the authenticated GitHub connector. Direct private git authentication is unavailable. Locked dependencies installed successfully with Python 3.13.5 (`uv sync --frozen --all-extras`) and the existing pnpm lockfile. Next.js 16.4.6 local documentation is available.

The first PostgreSQL helper attempt failed because AF_UNIX sockets are disallowed. TCP binding is supported, but each shell execution has its own network scope: a server started in a different execution is not reachable. Running PostgreSQL and pytest as children of the same execution resolved this and exercised the real database. The temporary server was PostgreSQL 16.2 from the `pgserver==0.1.4` development tool; production Compose uses PostgreSQL 17 and still requires its own gate. No project dependencies were changed for this development tool.

## Verification completed on this implementation

| Check | Result |
| --- | --- |
| Full source/test/migration/script Ruff lint | Passed |
| Full Python formatting check | Passed; 487 files |
| Runtime license audit | Passed; 113 allowed, zero warnings or denials |
| Web TypeScript and full ESLint | Passed |
| Web unit suite | 65 passed, including 14 new clipping and media-streaming cases |
| Final Next.js production build | Passed after the media-handler extraction and review fixes |
| Studio/clip/upload test selection on real PostgreSQL 16.2 | 67 passed, four failed; no database skips |
| New source-protection, idempotency, filtering and clip-limit database regressions | Passed in the PostgreSQL run |
| Actual API clip render | Passed via FastAPI TestClient, PostgreSQL and eager Celery; H.264/AAC, 1080×1920, 10.700 seconds, non-silent audio, visible captions |
| Browser suite | Seven cases authored, not executed successfully; Chromium launch is blocked by AF_UNIX permissions and the pinned browser download returned 403 |
| `scripts/gate.sh --web` | Lint, formatting and licenses passed; the script stopped because Docker is unavailable |
| Independent integration review | Completed; identified expiry/retry/refresh issues were fixed and re-reviewed |

The four existing integration-test failures are `test_project_from_a_finished_video_job_and_the_job_cannot_be_purged_under_it` (missing `espeak-ng`) and three upload-caption rendering tests (Whisper model could not load; the configured SOCKS transport lacks `socksio`). These failures have not been suppressed or reported as passes. Live ASR, production PostgreSQL 17, a distributed broker/worker and the complete exact-head gate remain unverified.

The connected Mac was discovered as a possible full-stack execution target, but Desktop Commander rejected the first command because this month's usage limit is exhausted. No command executed there. The tool explicitly says not to retry or reconnect; do not spend subsequent passes repeating this unavailable route. Continue useful implementation and available local checks while the release gate is blocked.

See [evidence/VERIFICATION.md](evidence/VERIFICATION.md), [the actual API output](evidence/api-clip.mp4), and [measured media properties](evidence/media-verification.json). The transcription and source are synthetic test fixtures; this does not establish real-recording transcription quality.

## Project creation recovery pass

The database receipt is scoped to the tenant and validated creation request; conflicting key reuse returns 409 and deleted receipts return 410. The new web code does not repeat a legacy unkeyed POST. Unit tests cover key validation, checkpoint round trips and conservative legacy matching; browser contract tests cover a lost request before commit, a lost response after commit, reload and stable request identity. Earlier media and test evidence belongs to the first implementation, not these later changes. The receipt migration passed offline PostgreSQL DDL generation, not live PostgreSQL execution. This runtime lacks the locked web dependencies and the earlier package fetch was blocked by DNS; full web and database execution remains a release blocker. No merge or deployment was performed.

## Known product gaps

- Project creation now has tenant-scoped durable receipts (migration 0034 and API commit `9eb7759b94b91c2f71846ae6adc8d18d3bd0024e`). The browser persists a separate creation UUID and canonical request name before POST; the proxy forwards only the operation-scoped UUID key. Lost requests and lost responses can be replayed with the identical body and key. Legacy unkeyed links only reconcile a single exact match and never reissue an uncorrelated POST. The backend and browser recovery regressions are authored; exact-head database and web tests remain pending.
- Stage orchestration still depends on the browser until transcription and clip submission complete. Add a server-owned workflow for unattended completion and worker restart recovery.
- Atomic source-minute/export quota reservations and the production billing/upgrade journey remain incomplete.
- Explicit promotional metadata and conversion attribution have not been added by this pass.

## Next pass

1. Refresh main, the integration branch/PR and exact-head checks; read the latest version of this checkpoint.
2. Acquire the shared integration lease without overwriting another active owner.
3. Resolve test/review findings in the customer flow and backend protection before adding scope.
4. Resolve the named provider/runtime failures and run production PostgreSQL 17 plus browser journeys. Retain actual media proof and inspect captions/audio. Do not repeat a known unavailable browser or Docker check without a changed capability.
5. Verify the new project-creation receipt and browser recovery together; implement server-owned workflow recovery and atomic quota reservations next. Advertising attribution follows the working core flow. Continue useful code work while an external execution gate is unavailable.
6. Checkpoint actual results, release the lease, and keep the PR draft while required gates remain blocked.

## Existing constraints and overlap

No GitHub Actions, live billing activation, unapproved paid provider calls, public social posting or production deployment. `VS-05-002` explicitly holds live billing. Respect these existing restrictions without treating routine local implementation as needing another permission request.

Open PRs #256 (standalone clipping), #314 (standalone remix planner), #296 (standalone funnel) and #258 (standalone brand kit) are not integrated equivalents of this customer flow. Review useful logic individually. #315 concerns a real transcript reorder issue; do not expose reorder claims without its verification. Avoid unrelated theme work in #324. Review job-attempt fencing in #239 before asserting crash-safe operation.
