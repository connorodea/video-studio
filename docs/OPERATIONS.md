# Operations Runbook

## Prometheus

Add this service to `compose.yaml` to run Prometheus alongside the stack:

```yaml
  prometheus:
    image: prom/prometheus:v3.1.0
    command:
      - --config.file=/etc/prometheus/prometheus.yml
      - --storage.tsdb.retention.time=30d
    volumes:
      - ./deploy/prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro
      - ./deploy/prometheus/alerts.yml:/etc/prometheus/alerts.yml:ro
      - ./metrics_token:/etc/prometheus/metrics_token:ro
      - prom_data:/prometheus
    ports:
      - "127.0.0.1:9090:9090"
    depends_on:
      - api

volumes:
  prom_data:
```

`/metrics` answers 503 until `VS_METRICS_TOKEN` is set on the API, so set it and write the same value to the token
file (`metrics_token`, one line). `deploy/prometheus/prometheus.yml` reads that file. UI: http://127.0.0.1:9090 (alerts at
`/alerts`). Prometheus must be on the same compose network as `api` since it scrapes `api:8080`.

## Alerts

**APIDown** (page): scrape of `api:8080/metrics` fails for 2 minutes — the API process is down or
the route is broken. Check (1) `docker compose ps api`, (2) `docker compose logs api --tail 200`,
(3) `curl http://127.0.0.1:8080/health`.

**High5xxRate** (page): >5% of requests to a route return 5xx over 10m (min 20 requests).
Check (1) API logs for tracebacks, (2) postgres health/connectivity, (3) recent deploys or
migrations that could break handlers.

**SlowRequests** (ticket): p95 of non-media routes exceeds 2s for 10m — media streaming routes
are excluded since large payloads dominate their latency. Check (1) DB query performance
(`pg_stat_statements`, slow query log), (2) API logs for slow requests, (3) host CPU/memory/IO
pressure.

**QueueBacklog** (ticket): >50 jobs in `queued` status for 15m — workers can't keep up.
Check (1) `docker compose ps worker`, (2) worker logs for errors/restarts, (3) raise
`--concurrency` or scale worker replicas.

**JobsFailing** (page): the cumulative `failed` counter jumps by more than 5 in 30m — jobs are
erroring at a rate worth waking someone. Check (1) which job types are failing (DB job table /
worker logs), (2) worker logs for tracebacks, (3) disk space on the `video_data` volume.

**NoWorkers** (ticket): jobs queued but none running for 10m — the celery worker is likely dead.
Check (1) `docker compose ps worker`, (2) `docker compose restart worker`, (3) worker logs for
startup failures (OOM, bad config).

## Backup / Restore

Production runs on the Video Studio VPS (`ssh HetznerVS`, `/opt/video-studio`, `compose.prod.yaml`). The
`scripts/backup.sh` / `scripts/restore.sh` pair works on the **local dev stack** (`docker compose` with the root
`compose.yaml`) only; never use them on the server.

### What is backed up

| Copy | Where | When | Alert |
| --- | --- | --- | --- |
| Verified `pg_dump -Fc` | `/var/backups/video-studio/` on the server disk | `vs-backup.timer`, 03:30 UTC | `BackupStale` (30 h) |
| Same dump, gpg AES256 | `s3://$VS_BACKUP_S3_BUCKET/video-studio/db/<stamp>/` | same run | `OffsiteBackupStale` (26 h) |
| `/data` (job media, uploads, assets, fonts) | `.../video-studio/media/files/`, incremental | same run | `OffsiteBackupStale` |
| Whole disk | Hetzner server backups, same account | daily | none; never restore-tested |

Nothing is deleted by default, on the server or off-site (litigation hold). Off-site retention stays off, and the
backup logs `retention off: keeping all off-site backups`, until both `VS_BACKUP_KEEP_DAILY` and
`VS_BACKUP_KEEP_WEEKLY` are set in `offsite.env`. **Setting both deletes older off-site database sets** (all but the
newest backup of each of the newest N days and M ISO weeks), so it needs Connor's written OK first because of the
hold. The media mirror keeps files even after they are deleted on the server, with or without retention.

### Off-site backups

`deploy/server/vs-backup.sh` dumps and verifies locally, then encrypts the dump with gpg on the host, and runs
`python -m video_studio.offsite_backup` inside the app image (boto3 is already there) to upload the dump, upload
new or changed `/data` files, and apply retention (off unless configured, see above). It then writes
`vs_offsite_backup_last_success_timestamp_seconds` to the node-exporter textfile directory.

One-time setup on the server (needs Connor: bucket, key and passphrase):

1. Create a bucket in a provider account separate from Hetzner, and a key scoped to that bucket.
2. `install -d -m 700 /etc/video-studio`; copy `deploy/server/offsite.env.example` to
   `/etc/video-studio/offsite.env` (mode 600) and fill it in.
3. Create the passphrase file as described in the example, and store a copy in the password manager.
4. Copy `vs-backup.sh` and `vs-restore.sh` to `/opt/video-studio/` (`release.sh` copies neither), then
   `systemctl start vs-backup.service && journalctl -u vs-backup.service -n 30` and look for `off-site ok`.

If `offsite.env` is missing or incomplete, the local dump still completes, the service exits 3, and
`OffsiteBackupStale` fires. Deploys call `VS_BACKUP_LOCAL_ONLY=1 vs-backup.sh`, so they never wait on the upload.

### Restore drill (monthly, touches nothing)

```
ssh HetznerVS
/opt/video-studio/vs-restore.sh --from-offsite latest --dry-run
```

This downloads the newest off-site set into `/var/backups/video-studio/restore/<stamp>/`, checks the encrypted
file against `MANIFEST.json`, decrypts it, checks the plain dump's sha256, and runs `pg_restore --list` in a
throwaway container with no network and no database. `--dry-run` also prints the commands `--apply` would run
and how many media files are missing locally. Exit codes: 3 config, 4 no backup for that date, 5 verify failed.

### Restore into production

```
/opt/video-studio/vs-restore.sh --from-offsite 2026-11-05 --apply --yes
```

Order: verify (as above), safety dump of the live database to
`/var/backups/video-studio/pre-restore-<stamp>.dump`, stop `api` + `worker`, `pg_restore --clean --if-exists`,
download media files missing from `/data` (existing files are never overwritten or deleted), start `api` + `worker`.
If a step fails, api/worker stay stopped and the safety dump path is printed.

### Server lost (new VPS)

1. Provision the host per `deploy/server/README.md`, deploy the same release (`CURRENT_TAG`), so Postgres starts
   empty and migrations run.
2. Restore `/etc/video-studio/offsite.env` and the passphrase file from the password manager.
3. `vs-restore.sh --from-offsite latest --apply --yes`.
4. Check `/ready`, log in, open a recent job's media.

### Local dev stack

```
scripts/backup.sh /path/to/destination
scripts/restore.sh /path/to/backup-dir --yes   # destructive
```

## Local Gate

Before merging anything:

```
scripts/gate.sh          # ruff, dependency license check, full pytest suite
scripts/gate.sh --web    # + dashboard frozen install, lint, typecheck, production build
scripts/gate.sh --docker # + build the stack and render one real job end to end (ffprobe-checked)
```

## Load testing

```bash
# one API key per line (one simulated user each); never downloads media
python scripts/loadtest.py --url http://localhost:8080 --keys keys.txt --duration-s 60 --read-rps 3 --create-every-s 40
```

Exit code 1 on any 5xx or when read p95 exceeds `--max-p95-ms` (default 500).

Baseline 2026-10-21 (MacBook, Docker via OrbStack, machine under heavy unrelated load, 5 pro-plan users, 60 s):

| endpoint | requests | p50 ms | p95 ms | p99 ms | errors |
|---|---|---|---|---|---|
| GET /v1/jobs | 656 | 8.5 | 80.3 | 276.4 | 0 |
| GET /v1/jobs/{id} | 243 | 10.0 | 130.1 | 464.6 | 0 |
| POST /v1/jobs | 8 | 29.3 | 171.0 | 213.0 | 0 |

Jobs: 8 created, 7 succeeded inside the window, 1 still rendering (worker concurrency 2).

## End-to-end edge-case suite

```bash
python scripts/e2e_edge.py                # 13 API scenarios against http://localhost:8080
python scripts/e2e_edge.py --chaos        # + worker SIGKILL mid-render, Redis down, Postgres down (local only)
```

Result 2026-10-22 on the Docker stack: 13/13 API scenarios pass; chaos scenarios pass (worker crash recovers on
attempt 2 via heartbeat + reaper; Redis down -> reads 200, creates 503; Postgres down -> 503 JSON + Retry-After,
automatic recovery).

Reliability rules the suite enforces:
- A running job's worker stamps `heartbeat_at` every 15 s. Each worker re-queues RUNNING jobs whose heartbeat
  is older than 90 s (every 60 s), and they resume from their saved stages.
- The same pass sends a new broker message for QUEUED jobs no worker has touched for 10 minutes (Redis restarted, or
  the message was dropped). Log line: `re-sent N queued job(s)`. A job only waiting behind a long backlog can get one
  extra message per 10 minutes; `claim()` lets one win and the other does nothing. A job deferred at its tenant's
  concurrency limit is stamped on each retry, so it is not picked.
- `/health` is liveness; `/ready` checks Postgres and Redis and returns 503 when either is down.

## Billing setup (Stripe test mode)

Video Studio uses its own Stripe account, never another business's. All steps use the Stripe CLI.

1. Log the CLI into the Video Studio account under its own project name:
   `stripe login --project-name video-studio`
2. Create the plan prices (idempotent; existing lookup keys are left alone). Amounts are in cents and have
   no defaults; `--dry-run` shows what would be created:
   `scripts/stripe_setup.sh --pro-cents <N> --business-cents <N>`
   The script refuses to run unless the project's account name is `Video Studio`
   (override with `VS_STRIPE_ACCOUNT_NAME`). Prices get the lookup keys `vs_pro_monthly` and
   `vs_business_monthly`, which `billing.PLAN_LOOKUP_KEYS` maps to the `pro` and `business` plans.
3. Forward webhooks to the local API and copy the printed signing secret into `VS_STRIPE_WEBHOOK_SECRET`:
   `stripe listen --project-name video-studio --forward-to localhost:8080/v1/billing/webhook`
4. Set `VS_STRIPE_SECRET_KEY` to the account's test secret key, then exercise the flow:
   `stripe trigger --project-name video-studio checkout.session.completed`

## First production renders with effects

Watch the first production renders with effects: memory and pids of the worker must stay under its
`mem_limit` 3500m and `pids_limit` 2048 (`deploy/server/compose.prod.yaml`) with 2 concurrent jobs
(`--concurrency=2`). Effects add one ffmpeg input per transition, overlay and sound, so a full template uses
more memory and threads than a plain render. Submit two effects jobs at the same time, then watch:

```bash
ssh HetznerVS "docker stats --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.PIDs}}\t{{.CPUPerc}}' video-studio-worker-1"
```

`MemUsage` must stay well below `3.418GiB` (3500m) and `PIDs` below 2048 for both renders. If either gets
close, or a job ends with an OOM kill (`docker inspect -f '{{.State.OOMKilled}}' video-studio-worker-1`),
raise `VS_WORKER_MEM_LIMIT` or remove effect layers from the template before more customers use it.
