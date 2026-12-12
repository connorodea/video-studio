# Persistent Budget Reservations and Crash Recovery

This document describes the P0 Budget/recovery layer for paid video-production providers (Replicate, fal.ai, OpenRouter/director).

## What was reused (no parallel cost system)

Instead of introducing a second cost ledger or parallel accounting system, this slice extends the existing infrastructure:

- **`agent_ledger` table (`src/video_studio/db.py`, `AgentLedgerEntry`)**: Extended via Alembic migration `migrations/versions/budget_recovery_01.py` with `entry_kind` (`"agent"` default for existing Claude rows, `"provider"` for job/director/media spend), `job_id`, `provider`, `operation`, `idempotency_key`, `input_hash`, `provider_request_id`, `provider_meta`, `attempts`, and `updated_at`, plus a tenant-scoped partial unique index `uq_agent_ledger_tenant_idempotency` on `(tenant_id, idempotency_key)` where `idempotency_key IS NOT NULL`.
- **`src/video_studio/agent/budget.py` and `src/video_studio/agent/costs.py`**: Reused `MICROS` (millionths of a dollar), `month_start`, `month_range`, and `ReconcileRefused`. Filtered existing Claude agent sums on `entry_kind == "agent"` so agent and provider rows coexist in one table without cross-contaminating Claude caps.
- **`CostBudget` (`src/video_studio/providers/budget.py`)**: Extended in place to support DB-backed atomic reservations, request ID recording, settlement, release, unknown-outcome marking, and provider reconciliation when `tenant_id` is supplied (while remaining backward-compatible in standalone unit tests without a DB).
- **Existing provider & director state**: Wired `ReplicateClient`/`ReplicateImageProvider`/`ReplicateVideoProvider` (`src/video_studio/providers/replicate.py`), `FalClient`/`FalImageProvider`/`FalVideoProvider` (`src/video_studio/providers/fal.py`), `research.llm.Budget`/`Usage`/`OpenRouterChat` (`src/video_studio/research/llm.py`), `director.llm.Director` (`src/video_studio/director/llm.py`), `director.runner.run_director` (`src/video_studio/director/runner.py`), `pipeline.py`, and `jobs.py`.

## Concurrency & Cap Enforcement

Every persistent `CostBudget.reserve()` call executes inside a single PostgreSQL transaction:

1. Acquires deterministic transaction-scoped locks (`pg_advisory_xact_lock` on deployment when a global cap is configured, then per-tenant advisory lock, then `SELECT ... FOR UPDATE` on `tenants` and `jobs` rows) so deadlocks are impossible and concurrent workers are strictly serialized.
2. Computes current spend directly from `agent_ledger` (never from in-memory counters): `settled` rows contribute `actual_micros`, `released` rows contribute `0`, and `reserved`/`uncertain` rows contribute `reserved_micros` (fail-closed).
3. Enforces aggregate per-job (`VS_REPLICATE_MAX_USD_PER_JOB`, `VS_FAL_MAX_USD_PER_JOB`, `VS_DIRECTOR_MAX_USD_PER_JOB`), per-tenant monthly (`VS_PROVIDER_TENANT_MONTHLY_BUDGET_USD`), and optional deployment monthly (`VS_PROVIDER_MONTHLY_BUDGET_USD`) caps atomically before inserting the `reserved` row.

## Crash Recovery, Retries, and Reconciliation

- **Pre-dispatch retryable failure** (e.g., connection error / HTTP 429 / 503 before the provider accepts a request): the reservation stays `reserved` with `provider_request_id = NULL`. Retrying with the same `(tenant_id, idempotency_key)` reuses the existing reservation row (incrementing `attempts` without double-counting against caps) and resends the identical `Idempotency-Key`.
- **Crash after provider dispatch before settlement**: `record_request()` commits `provider_request_id` (and status/result URLs) immediately when the provider accepts the request. On restart, calling the provider with the same `idempotency_key` finds the existing row and polls/reconciles the existing `provider_request_id` instead of issuing a second `POST`, settling the single ledger entry once.
- **Unknown outcome without a provider request ID**: marked `uncertain` so `reserved_micros` continues counting fail-closed against caps until reconciled via `POST /v1/budget/reservations/{id}/reconcile` or `video-studio budget reconcile`.

## Tenant Isolation

- All caps, idempotency keys (`uq_agent_ledger_tenant_idempotency`), queries, and reconciliation routes are strictly scoped to `tenant_id`.
- Another tenant's reservation returns `404` on both `GET` and `POST .../reconcile`.
