# VS-16-001 slice B verification

A 4-second 360×640 MP4 with audio, a subtitle stream, two chapters, and a hard cut went through upload completion,
`POST /v1/intel/reference-profiles`, the Celery `generate` task, job polling, and tenant-scoped profile retrieval.
FFprobe confirmed the source streams and duration. The job took one attempt and left the tenant's render usage unchanged.

```json
{
  "duration_s": 4.0,
  "width": 360,
  "height": 640,
  "fps": 30.0,
  "word_count": 5,
  "wpm": 75.0,
  "cut_times_s": [1.5],
  "cuts_per_min": 15.0,
  "shot_lengths": {"count": 2, "mean": 2.0, "median": 2.0, "p10": 1.5, "p90": 2.5},
  "chapter_count": 2,
  "chapter_lengths_s": [1.5, 2.5],
  "scene_threshold": 0.3
}
```

The job-path test is in `tests/test_api_intel_profiles.py`. It ran with a temporary SQLite harness because this
session's sandbox denied connections to local Postgres. The harness exercises the API and Celery task with real FFmpeg
and mocks paid providers. Postgres row locking and Alembic schema verification still require a database-enabled session.

The implementation follows the slice's final product constraint prohibiting platform page downloads. YouTube,
TikTok, and Instagram pages are refused. The gated downloader and its platform-specific audit and limit tests
were excluded.
