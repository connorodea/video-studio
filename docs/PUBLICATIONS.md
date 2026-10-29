# Publications

A publication is the durable record of one intent: put one rendered video file on one channel profile
(`docs/CHANNELS.md`). Code: `src/video_studio/publications.py`, table `publications` (migration `0016`).

Status: domain layer, worker step and HTTP API (`/v1/publications`, `src/video_studio/publication_api.py`; see
docs/API.md "Publications"). No CLI command or Celery task calls it yet, and no live YouTube upload has been made
with it (blocked on the OAuth client, TASK-0002).

## States

```
draft -> awaiting_review -> approved -> uploading -> processing -> scheduled | published
               ^                |           |
               +---- edit ------+           +-> reconciliation_required -> processing | approved
                                            +-> approved again (retryable, with backoff) | failed
canceled: from draft, awaiting_review, approved, failed or reconciliation_required
```

| Step | Function | Rule |
|---|---|---|
| Create | `create(db, profile, path, metadata, job_id=, publish_at=)` | Hashes the file (SHA-256). Applies the channel's disclosures (`default_metadata`). Fixes the destination channel id. |
| Submit | `submit(pub)` | draft → awaiting_review |
| Edit | `edit(pub, metadata=, publish_at=, set_publish_at=)` | Any change bumps `metadata_version` and drops the approval. |
| Approve | `approve(pub, metadata_version, artifact_sha256)` | Must name the current version and checksum, or it is refused. |
| Claim | `claim_next(db, worker)` | `FOR UPDATE SKIP LOCKED`, 30 min lease, `attempts += 1`. |
| Upload | `run_upload(pub_id, worker, session_factory=, signing_secret=, credentials_for=)` | Re-checks file checksum, destination channel and `publish_at` before sending. |
| Lease expiry | `expire_leases(db)` | A worker that stopped mid-upload → `reconciliation_required`. |
| Processing | `record_processing(pub, videos_list_item)` | Ready only when `status.uploadStatus == processed`. |
| Reconcile | `reconcile(pub, signing_secret)` | Asks YouTube about the saved upload session. Never uploads. |
| Resolve | `resolve(pub, video_id=)` or `resolve(pub, confirmed_absent=True)` | An operator's answer after checking the channel. |
| Cancel | `cancel(pub)` | Refused once YouTube holds the video; the error names the video id and says to use YouTube Studio. |

## Duplicates and unknown outcomes

- One live record per (channel, artifact checksum): partial unique index `uq_publications_live_intent`
  (`state <> 'canceled'`). A repeated request raises `DuplicateIntent` with the existing id.
- The resumable session URI is sealed (`tenant_secrets`, AES-GCM, tenant id as associated data) and committed in its
  own transaction the moment the uploader reports it. It is a secret: it accepts bytes without OAuth.
- `PublishError.outcome_unknown` or a lost worker → `reconciliation_required`. These rows are never claimed again
  automatically.
- `reconcile` sends an empty `PUT` with `Content-Range: bytes */<size>` to the saved session (Google's resumable
  protocol). 200/201 → the real video id, state `processing`. 308 → the upload never finished, and a resumable
  upload creates the video only on its last byte, so state `approved` (safe to upload again). 404/410 → the session
  is gone; that does not prove absence, so the row stays until an operator resolves it.
- This prevents silent duplicates. It is not exactly-once publishing: no third-party API gives that.

## Retries

| Error kind | Result |
|---|---|
| `network`, retryable, attempts < 5 | `approved`, `next_attempt_at` = now + 5, 10, 20, 40 min (max 6 h) |
| `quota` | `approved`, `next_attempt_at` = now + 6 h (quotas reset at midnight Pacific) |
| `auth`, `rejected`, `missing_file`, or attempts used up | `failed` |
| any `outcome_unknown` | `reconciliation_required` |
| Python errors (TypeError, ...) | propagate; the lease expires into `reconciliation_required` |

## Scheduling and time zones

- `publish_at` is stored in UTC. `display_timezone` keeps the channel's IANA zone for display.
- A scheduled publication must be private: YouTube's `status.publishAt` makes it public at that time.
- `local_to_utc(day, time, tz)`: a skipped local time (spring forward) moves forward by the gap (02:30 → 03:30);
  a repeated local time (fall back) uses the first occurrence.
- `next_slots(channel_config, after, count)` walks the channel cadence in local wall-clock time, so 09:00 stays
  09:00 local across a DST change.

## Metadata sent

`youtube.build_metadata(..., publish_at=, contains_synthetic_media=)` adds `status.publishAt` and
`status.containsSyntheticMedia` (YouTube's altered or synthetic content disclosure). Both are omitted when not set,
so existing callers send the same body as before.

## Not done yet

- CLI commands; a Celery task that runs `claim_next` / `run_upload` / `expire_leases`.
- A live poller that calls `videos.list(part=status,processingDetails)` and feeds `record_processing`.
- Caption and thumbnail upload; un-scheduling a `scheduled` video through the API.
