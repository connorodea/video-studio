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

## Native clip render reservation pass — November 23, 2026 (local), November 24 UTC

- Main refreshed at `c245c01af7f71c971bc085d2788ea21d613907ed`; incoming feature head `955e36758fb242c702abcc54e555118b2e7f6a1d`.
- Implementation `e149b7d0c032fe0c8ca678bc32cb6a024b38a170`; follow-up `73e68b2200a3594ed85d2873c85c642c6d4ba548` (tree `98fcccedf2ad620356e49958905e1f4c683c2bf5`).
- Reserve requested count × maximum seconds against the existing monthly render quota in the existing tenant-locked Studio admission transaction. The pending job row is the durable reservation; one SQL snapshot counts pending reservations and completed usage, including jobs carried over from the previous billing period. No new counter table or changed plan defaults. Same-key replay returns the existing job; cancelled/failed jobs no longer reserve; succeeded jobs count actual duration instead.
- The account API exposes `usage.render_seconds_reserved` separately from completed output. Batch admission counts native bundle reservations instead of treating each bundle as a single estimated video. Recheck the per-video entitlement under the tenant lock. Refuse invalid legacy counts and measured clip durations above the requested maximum in the worker.
- Verification: Python 3.13.5, isolated copies of the actual committed source and tests with Git blob hashes checked against `73e68b2`: quotas.py `cd3a06ef3209a6f780beac25e7c51f4de4d09666`; test_clip_quota_unit.py `8438adf5e38541b159eb924878bc45f34b9de9cf`. Command `PYTHONPATH=. python -m pytest -q tests/test_clip_quota_unit.py` exited 0: **4 passed in 0.04s**. Scope: pure quota logic only, not the full checkout or database.
- Authored PostgreSQL API regressions for concurrent near-budget requests, replay, cancellation, actual-duration settlement, tenant isolation, failure and period rollover; worker regressions for negative counts and measured overshoot. These were not executed in this pass. No new real-media proof; earlier media evidence remains associated with the original implementation. Full Python lint/format, production PostgreSQL 17, distributed workers, web browser and exact-head gates remain outstanding. No independent reviewer signoff on these changes.
- Reviewed PR #239's existing proposed attempt-fencing and deferred usage settlement; it remains open and has not been integrated. It addresses stale attempts and writes StudioUsage in the locked success transaction instead of before object-store publication. Do not duplicate that common-worker repair or claim crash-safe billing until reviewed and verified with this branch.
- Scope limitation: the new reservation enforces clip-to-clip admission, not hard admission of every mixed legacy render kind. Ordinary single-job admission still uses the existing budget policy; non-clip work admitted with partial remaining quota can overshoot. Source-minute and export-count limits are not yet separate commercial entitlements. Finalize the shared reservation/settlement contract and review behavior under plan downgrade before calling quota enforcement complete.

## Known product gaps

- Project creation now has tenant-scoped durable receipts (migration 0034 and API commit `9eb7759b94b91c2f71846ae6adc8d18d3bd0024e`). The browser persists a separate creation UUID and canonical request name before POST; the proxy forwards only the operation-scoped UUID key. Lost requests and lost responses can be replayed with the identical body and key. Legacy unkeyed links only reconcile a single exact match and never reissue an uncorrelated POST. The backend and browser recovery regressions are authored; exact-head database and web tests remain pending.
- Stage orchestration still depends on the browser until transcription and clip submission complete. Add a server-owned workflow for unattended completion and worker restart recovery.
- Native clip bundle render-seconds reservation implemented; cross-kind hard quota enforcement, attempt-fenced usage settlement, source-minute/export-count entitlement decisions and production billing/upgrade journey remain incomplete.
- Explicit promotional metadata and conversion attribution have not been added by this pass.

## Next pass

1. Refresh main, the integration branch/PR and exact-head checks; read the latest version of this checkpoint.
2. Acquire the shared integration lease without overwriting another active owner.
3. Resolve test/review findings in the customer flow and backend protection before adding scope.
4. Resolve the named provider/runtime failures and run production PostgreSQL 17 plus browser journeys. Retain actual media proof and inspect captions/audio. Do not repeat a known unavailable browser or Docker check without a changed capability.
5. Implement the server-owned workflow using durable stage identity and native Studio transcribe/clip jobs; use existing worker maintenance and idempotent queue contracts rather than a parallel renderer. Prove recovery after API/worker interruption and a closed browser. Reconcile #239 and extend the reservation/settlement contract to mixed job types and entitlement changes; do not invent new commercial caps. Verify the project-creation receipt and browser recovery together. Advertising attribution follows the working core flow. Continue useful code work while an external execution gate is unavailable.
6. Checkpoint actual results, release the lease, and keep the PR draft while required gates remain blocked.

## Existing constraints and overlap

No GitHub Actions, live billing activation, unapproved paid provider calls, public social posting or production deployment. `VS-05-002` explicitly holds live billing. Respect these existing restrictions without treating routine local implementation as needing another permission request.

Open PRs #256 (standalone clipping), #314 (standalone remix planner), #296 (standalone funnel) and #258 (standalone brand kit) are not integrated equivalents of this customer flow. Review useful logic individually. #315 concerns a real transcript reorder issue; do not expose reorder claims without its verification. Avoid unrelated theme work in #324. Review job-attempt fencing in #239 before asserting crash-safe operation.

## Durable backend stage handoff — November 24 UTC

- Incoming feature head `a732dcb78cecc87c855f85f02fcaf5e4afd2b7f5`, main `c245c01af7f71c971bc085d2788ea21d613907ed`.
- Added tenant-scoped workflow start/replay, status and pending-handoff cancellation endpoints, native job/pointer atomic commit, worker reconciliation, and source protection across the inter-job gap. Native job status and error remain authoritative; no parallel renderer. First-stage admission and the subsequent clip admission use existing limits; preflight is not a cross-stage reservation. Transient quota/concurrency deferrals are bounded to one hour after transcription. This backend slice is not yet wired into the dashboard. The authored PostgreSQL regression tests cover concurrent handoff, replay, tenant isolation, cancellation, source retention and failure. Full exact-head execution and review remain outstanding.
- Next: verify migration and runtime tests, integrate dashboard workflow polling/recovery and native job cancellation, then reconcile #239 and remaining quota/entitlement gaps. Keep draft and live-billing hold.

### Exact implementation and verification

- Implementation `2555c53b90845340a623f1b3abe6b2a49c2a4a49`, follow-up code head `4796180e5ec6ea7ded5977f2b1ab824e37b22f1c`, tree `cf199adf6707b48cfc584cf006fa6f146840959b`. Reconciliation runs in the existing worker periodic pass; fixed the cold-worker API/router import order on static review. Existing native job creation/dispatch behavior is preserved. A stage job and its workflow pointer share a DB transaction; the existing lost-job reaper handles a missing broker message. Cancellation of a running native stage uses the existing job cancel endpoint; the workflow cancel endpoint handles only the gap before clip admission. The workflow can observe subsequent terminal state on its next tick. At most one active workflow per project, and active workflows are bounded by existing plan concurrency. Uploaded recordings only; existing manual Studio routes remain supported. The existing mutable Studio project is not a frozen edit snapshot.
- Reviewed current #239, #256, #314, #296, #258, #315 and #324 file lists. Only #239 shares `worker.py`; its proposed changes are to the Celery retry handler, not the periodic pass. It is still open and not integrated. No overlapping theme/reorder/standalone changes made.
- Executed exact migration file `0035_clip_workflows.py` in isolation after verifying `git hash-object` matched remote blob `a3fe6558e47723a67f3d28f9333486dc179f9ed1`. Python 3.13.5, SQLAlchemy 2.0.50, Alembic 1.18.4. PostgreSQL offline DDL upgrade/downgrade generated successfully using `MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, ...})` and `Operations.context`; checked five foreign keys, two indexes, tenant/key uniqueness and drop table. Exit 0. SQLite in-memory migration smoke applied upgrade, checked duplicate tenant/key rejection and same key across tenants, job SET NULL and upload CASCADE, and ran downgrade; exit 0. These are isolated migration checks, not PostgreSQL application or tenant isolation proof.
- Six PostgreSQL HTTP/worker regression tests authored in `tests/test_clip_workflows.py`: tenant replay/concurrent reconciliation, source retention, pending cancellation, native failure, capacity deferral, interruption between commit and dispatch, and handoff expiry (retention/replay grouped in one test). Not executed: this runtime has neither the checkout's locked dependencies (including Celery, psycopg, Redis and Strawberry) nor PostgreSQL. No repeat attempt against the exhausted Mac route or the previously blocked browser/Docker route. No Ruff/full gate, browser, actual media or independent reviewer signoff for this head. Initial media evidence is unchanged and historical. No new provider calls, no deployment, no merge, no live billing.
- Next actionable slice: wire the dashboard's persisted workflow creation key and workflow ID to these endpoints, use native job status and clip file APIs for the display, preserve existing sessions that used direct job IDs, and cover reload, 503/lost response, cancellation during handoff, and terminal error/retry. Validate the backend PostgreSQL regression suite and worker recovery before claiming unattended production operation. Continue to reconcile #239's attempt fencing, mixed-kind quotas and test-mode billing. PR #325 remains draft.


## Unified workflow cancellation — November 24 UTC

- Main unchanged at `c245c01af7f71c971bc085d2788ea21d613907ed`; incoming feature head `11512e24e8954bb1dfad5e451d55febc60cb67e2`. Implementation `c30980a420fad6af55dda5a550a21a125c33654b` (tree `af48c174bdae96591c5ba5fde9e828670f9593e4`), verified remote PR #325 head after update. Existing overlap PRs #239, #256, #314, #296, #258, #315, #324 remain open; #239 changes common jobs/worker code, which this slice leaves untouched.
- Fixed a race in the earlier split cancellation contract: a caller can now cancel via `POST /v1/studio/clip-workflows/{id}/cancel` during any active stage or the handoff. It locks the current native job before the tenant/workflow, matching worker claim ordering; a changed stage pointer causes rollback and a bounded re-read, not a second job lock under the tenant lock. Queued jobs and their workflows cancel atomically. Running jobs retain source/concurrency ownership with the native cancel flag; `cancel_pending` is visible on workflow reads. A late successful transcription with a cancellation flag cannot admit clips. Already-completed clip results remain succeeded and downloadable. Terminal cancellation replay returns the actual terminal workflow state, not a false cancellation claim. A transient 409 stage-change response is retryable. Legacy direct native job cancellation remains supported.
- Five additional PostgreSQL regressions authored in `tests/test_clip_workflows.py`: queued cancellation/replay/cross-tenant denial, running transcription cancellation with late success, cancellation after clip handoff, preserving completed clips, and concurrent handoff/cancel. These join the six prior DB workflow tests; **none of the eleven were run in this runtime**.
- Verification: remote readback of application blob `e58b388631643cbe6f5b22fd591d892e0e7e0ccd`, test blob `79c6eab673f83b1a44143b9e05152cbdc595b9ce`; reviewed actual two-file diff, all `_workflow_out` call sites and native worker lock order. Local `python /tmp/clipping-pass4/smoke.py` (Python 3.13.5, isolated source-fragment harness; temporary local file) exited 0 after checking exact fragment lengths/FNV-1a (`1225/70717b76`, `3086/b31ca348`, `2863/acb9e7b3`) against committed source and compiling them. Six smoke scenarios passed: queued transcript, pending handoff, queued clips, completed clips (each replayed), running transcript late-success cancellation, and cross-tenant refusal. These used minimal SQLite-mapped rows, not the application schema, HTTP authentication, PostgreSQL row locks, a real worker or a full checkout. No PostgreSQL concurrency, source-retention, lint, browser, media or full-gate pass is claimed. The initial media proof remains historical.
- The authorized local Next.js guide required by `web/AGENTS.md` is absent (no checkout/installed Next docs; previous package resolution was blocked), so this pass did not change web source. Do not interpret the backend fix as a customer-facing completed workflow. The current runtime also lacks the locked Python stack and PostgreSQL; do not retry the exhausted Mac route or unavailable browser/Docker checks absent a changed capability.
- Next: materialize the locked web environment and read its required Next.js guide, then add durable workflow POST/GET/cancel to the existing Studio proxy and clip workspace. Persist stable creation key, exact options and workflow ID, replay a lost response, resume polling after reload, show `cancel_pending` until the worker settles, and use native clip job/files for playback. Keep legacy saved job sessions working. Then run the actual PostgreSQL workflow regressions and reconcile #239, mixed-kind quota enforcement, onboarding/test-mode billing, and promotion. PR remains draft. No commercial cap changes, provider calls, merges, deployment, live billing or publication.

## Project integrity during a durable workflow — November 24 UTC

- Main refreshed at `c245c01af7f71c971bc085d2788ea21d613907ed`; incoming feature head `215592a234d8f79c55ec20ac933cad4dffa72c6d`. Reviewed actual overlapping PRs #239, #256, #314, #296, #258, #315 and #324; no changes to their files except the existing clipping-owned Studio API. No merge or deployment.
- The previous code allowed a project to be deleted or its transcript/cut edited while a durable workflow was queued, running or waiting; an independently submitted native transcription could also replace the words during processing. Hold the existing project row lock for competing direct transcription/clip admission and workflow admission; reject active-workflow deletion, edits/undo and new direct stage jobs with an actionable 409. Workflow creation rejects previously admitted direct native transcription or clip jobs on the same project. Preserve authenticated read/name/folder updates, idempotent native replay and the worker-owned handoff. The existing tenant -> project -> upload admission lock order is retained; edit/deletion paths do not take a tenant lock. This is an application-level guard, not a frozen transcript snapshot or a fix for stale worker attempts (#239).
- Four PostgreSQL regression cases authored in `tests/test_clip_workflows.py`: active project deletion/edit/direct-stage protection; already queued direct transcription and clip jobs with terminal replay; concurrent direct transcription versus workflow start. Not executed; locked Python project dependencies and PostgreSQL are not available in this runtime. Existing eleven workflow cases also remain unexecuted here.
- Local `python /tmp/clipping-pass5/smoke.py` exited 0: seven isolated helper scenarios (no row and each of six workflow states), tenant/project exclusion verified in each state using a minimal SQLAlchemy SQLite mapping. Exact candidate helper fragment length 876, FNV-1a c45da524. This is not an integrated API, PostgreSQL locking or concurrency test. No full gate, new media proof, web test/build or independent review. The required Next.js package and its local guide are absent, so dashboard changes were not attempted. Do not repeat the exhausted Mac or unchanged Docker/browser failures.
- Next: dashboard workflow ID/key recovery and cancellation using the actual locked Next.js environment; run all workflow/database regressions and reconcile #239. Continue existing PR #325 and the existing live-billing hold. Not production ready.
