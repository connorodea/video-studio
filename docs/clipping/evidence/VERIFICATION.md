# Clipping integration evidence — November 23, 2026

This is evidence for a draft integration change, not a production-release certificate. The source baseline was main `c245c01af7f71c971bc085d2788ea21d613907ed`. Its Git tree, reconstructed from connector metadata, matched `41cecb0224dee7f4ea2b9012594c966777d81cfc`. Every materialized unchanged source blob was hash verified; original versions of changed files were also verified. The local review commit was synthetic; the integration commit uses the actual upstream parent.

## Checks

```text
uv sync --frozen --all-extras --python /usr/bin/python3.13
  passed with the committed lockfile (Python 3.13.5)

ruff check src tests migrations scripts
  passed
ruff format --check src tests migrations scripts
  487 files already formatted
python scripts/license_check.py
  113 runtime packages: ALLOW 113, WARN 0, DENY 0
git diff --check
  passed

web: pnpm typecheck
  passed
web: pnpm lint
  passed
web: pnpm test:unit
  65 passed, including 14 new clipping/media cases
web: pnpm build
  passed on the final implementation, including /clips and both new API routes

pytest -q tests/test_studio_clip_limits.py tests/test_studio_api.py tests/test_upload_api.py
  real PostgreSQL 16.2: 67 passed, 4 failed in 80.96 seconds; no DB skips

scripts/gate.sh --web
  lint, formatting and licenses passed
  stopped at database orchestration: docker: command not found
```

The database selection ran with the repository's real Alembic migrations, SQLAlchemy sessions and PostgreSQL queries. A temporary TCP PostgreSQL process and pytest were started within one isolated execution so localhost was shared. The `pgserver==0.1.4` binary was a separate development tool, not an application dependency. Production uses PostgreSQL 17; this run does not replace that version's gate.

## Unresolved test failures

1. `tests/test_studio_api.py::test_project_from_a_finished_video_job_and_the_job_cannot_be_purged_under_it`: the ordinary generated-video path reported `espeak-ng is not installed`.
2. `tests/test_upload_api.py::test_upload_then_caption_job_produces_a_short`: Whisper model initialization failed; configured SOCKS transport lacks `socksio`.
3. `tests/test_upload_api.py::test_upload_whose_audio_ends_early_is_captioned_at_full_length`: same model/runtime failure.
4. `tests/test_upload_api.py::test_upload_job_output_is_capped_at_the_plan_video_length`: same model/runtime failure.

All new database regressions in this change passed. The existing failures remain visible and must be resolved in the proper runtime. No test was weakened or reclassified to hide these failures.

## Actual API-rendered video

- [api-clip.mp4](api-clip.mp4): unmodified file downloaded by `test_clips_are_vertical_videos_with_a_score_file` through the authenticated job-files/media API.
- [api-caption-frame.png](api-caption-frame.png): frame extracted at 0.8 seconds and visually inspected. Both caption words are readable within the vertical frame.
- [media-verification.json](media-verification.json): request settings, selection metadata, codecs, dimensions, duration, audio measurements and SHA-256.

Measured output: H.264 video and AAC audio at 1080×1920, 30 fps. Encoded duration and selected timeline are both 10.700 seconds. Audio peak is −11.4 dB and mean is −18.1 dB. The recording is a synthetic test pattern with test audio; transcript words are supplied by the fixture. FastAPI routes, the real database, eager Celery task execution, selection, rendering, captions, encoding and authenticated download all execute.

This proves the exercised API/render path. It does not prove live speech recognition, real-person framing, a distributed queue, browser playback or commercial content quality.

## Browser and review status

Seven clipping browser-contract scenarios cover the happy path, reload recovery, missing resources, rate limits, preference preservation, lost enqueue responses and stale download responses. Chromium could not open a page in this runtime: the pinned download returned 403; the installed browser's process-singleton socket failed with `Operation not permitted`. These are unexecuted cases, not passing tests.

Independent review identified and verified fixes for an expiry snapshot race, retry-key preservation after transcription, stale media refreshes, project recovery pagination, accepted-request replay after entitlement changes and fractional job progress. A final review of the streaming extraction found no new blocking defect. The reviewer retained the project-creation idempotency gap as a P0 issue.

## Release gates still required

The integration remains draft until the complete exact-head local gate, PostgreSQL 17, browser journey, actual ASR/provider configuration, distributed worker recovery, atomic usage reservation and operational checks pass. No `local-gate=success` status was posted, and no production deployment or live billing activation was performed.
