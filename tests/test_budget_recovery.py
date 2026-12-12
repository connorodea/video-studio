"""P0 Budget/recovery exit-gate tests against real PostgreSQL.

Proves:
1. Two concurrent workers cannot together exceed an aggregate per-job or per-tenant cap.
2. A crash after a provider call before recording reconciles on restart without double billing.
3. Retries reuse the existing reservation and the same idempotency key without double-counting against caps.
4. Strict tenant isolation across DB ledger, idempotency keys, caps, reconciliation, and HTTP API.
"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import select

from video_studio.config import get_settings
from video_studio.db import AgentLedgerEntry, Job, session_scope, utcnow
from video_studio.director.llm import CapReached, Director, DirectorConfig
from video_studio.providers.base import ProviderError
from video_studio.providers.budget import (
    PROVIDER_ENTRY_KIND,
    BudgetCapExceeded,
    CostBudget,
    ReconcileOutcome,
    Reservation,
    reconcile_job_entries,
)
from video_studio.providers.fal import FalClient, FalImageProvider
from video_studio.providers.replicate import ReplicateClient, ReplicateImageProvider
from video_studio.research.llm import Budget as ResearchBudget
from video_studio.research.llm import Usage

API_REPLICATE = "https://api.replicate.com/v1"
CREATE_REPLICATE_IMAGE = f"{API_REPLICATE}/models/black-forest-labs/flux-schnell/predictions"
REPLICATE_IMG_URL = "https://replicate.delivery/pbxt/recovered.jpg"

FAL_SUBMIT = "https://queue.fal.run/fal-ai/flux/schnell"
FAL_STATUS = "https://queue.fal.run/fal-ai/flux/schnell/requests/fal-req-1/status"
FAL_RESULT = "https://queue.fal.run/fal-ai/flux/schnell/requests/fal-req-1"
FAL_IMG_URL = "https://fal.media/files/recovered.png"


def _make_job(tenant_id: str, topic: str = "Budget recovery test") -> uuid.UUID:
    with session_scope() as db:
        job = Job(tenant_id=uuid.UUID(tenant_id), topic=topic)
        db.add(job)
        db.flush()
        return job.id


def _provider_rows(tenant_id: str, job_id: uuid.UUID | None = None) -> list[AgentLedgerEntry]:
    with session_scope() as db:
        q = select(AgentLedgerEntry).where(
            AgentLedgerEntry.entry_kind == PROVIDER_ENTRY_KIND,
            AgentLedgerEntry.tenant_id == uuid.UUID(tenant_id),
        )
        if job_id is not None:
            q = q.where(AgentLedgerEntry.job_id == job_id)
        rows = list(db.execute(q.order_by(AgentLedgerEntry.created_at)).scalars())
        for r in rows:
            db.expunge(r)
        return rows


# ---------- Exit Gate 1: Concurrent workers cannot together exceed a cap ----------


def test_two_concurrent_workers_cannot_exceed_tenant_cap(database, make_tenant):
    tenant_id, _ = make_tenant("concurrent-tenant")
    tid = uuid.UUID(tenant_id)
    job_a = _make_job(tenant_id, "Job A")
    job_b = _make_job(tenant_id, "Job B")

    barrier = threading.Barrier(2)
    outcomes: list[tuple[str, Any]] = []
    lock = threading.Lock()

    def worker(job_id: uuid.UUID, label: str) -> None:
        budget = CostBudget(max_usd=1.00, tenant_id=tid, job_id=job_id, tenant_max_usd=0.10, provider="replicate")
        barrier.wait()
        try:
            res = budget.reserve(0.06, f"op-{label}", idempotency_key=f"concurrent-tenant:{label}")
            with lock:
                outcomes.append(("ok", res))
        except BudgetCapExceeded as exc:
            with lock:
                outcomes.append(("denied", exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker, job_a, "worker-1")
        f2 = pool.submit(worker, job_b, "worker-2")
        f1.result()
        f2.result()

    oks = [o for o in outcomes if o[0] == "ok"]
    denied = [o for o in outcomes if o[0] == "denied"]
    assert len(oks) == 1
    assert len(denied) == 1
    assert denied[0][1].scope == "tenant"

    rows = _provider_rows(tenant_id)
    assert len(rows) == 1
    assert rows[0].reserved_micros == 60_000


def test_concurrent_workers_on_same_job_cannot_exceed_job_cap(database, make_tenant):
    tenant_id, _ = make_tenant("concurrent-job")
    tid = uuid.UUID(tenant_id)
    job_id = _make_job(tenant_id, "Shared Job")

    n_workers = 4
    barrier = threading.Barrier(n_workers)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(idx: int) -> None:
        budget = CostBudget(max_usd=0.05, tenant_id=tid, job_id=job_id, provider="replicate")
        barrier.wait()
        try:
            budget.reserve(0.03, f"scene-{idx}", idempotency_key=f"job-race:{idx}")
            with lock:
                outcomes.append("ok")
        except BudgetCapExceeded as exc:
            assert exc.scope == "job"
            with lock:
                outcomes.append("denied")

    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        for fut in [pool.submit(worker, i) for i in range(n_workers)]:
            fut.result()

    assert outcomes.count("ok") == 1
    assert outcomes.count("denied") == n_workers - 1
    rows = _provider_rows(tenant_id, job_id)
    assert len(rows) == 1
    assert rows[0].reserved_micros == 30_000


def test_concurrent_director_workers_enforce_shared_tenant_cap(database, make_tenant):
    class Out(BaseModel):
        value: str

    class SlowChat:
        def structured(self, step, model, system, user, schema, budget, temperature=0.2, images=None):
            budget.check(step)
            budget.usage.append(Usage(step, model, 100, 50, 0.04, 0.01, provider_request_id=f"gen-{step}"))
            return schema.model_validate({"value": step})

    tenant_id, _ = make_tenant("concurrent-director")
    tid = uuid.UUID(tenant_id)
    job_a, job_b = _make_job(tenant_id, "Dir A"), _make_job(tenant_id, "Dir B")
    cfg = DirectorConfig(models={"writer": "anthropic/claude-haiku-5.5"}, max_usd=0.50)

    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def run_worker(job_id: uuid.UUID, step: str) -> None:
        ledger = CostBudget(0.50, tenant_id=tid, job_id=job_id, tenant_max_usd=0.06, provider="director")
        director = Director(SlowChat(), cfg, ResearchBudget(0.50, 60.0, ledger=ledger))
        barrier.wait()
        try:
            director.ask(step, "writer", "sys", f"prompt-{step}", Out)
            with lock:
                results.append("ok")
        except CapReached:
            with lock:
                results.append("cap")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_worker, job_a, "step-a")
        f2 = pool.submit(run_worker, job_b, "step-b")
        f1.result()
        f2.result()

    assert results.count("ok") == 1
    assert results.count("cap") == 1
    rows = _provider_rows(tenant_id)
    assert len(rows) == 1
    assert rows[0].state == "settled"
    assert rows[0].provider_request_id is not None


# ---------- Exit Gate 2: Crash after provider call reconciles on restart, not billed twice ----------


def test_replicate_crash_after_provider_call_reconciles_on_restart_without_double_billing(
    database, make_tenant, tmp_path
):
    tenant_id, _ = make_tenant("replicate-crash")
    tid = uuid.UUID(tenant_id)
    job_id = _make_job(tenant_id, "Replicate Crash")

    post_calls: list[httpx.Request] = []
    get_pred_calls: list[httpx.Request] = []
    crash_first_poll = {"armed": True}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url == CREATE_REPLICATE_IMAGE:
            post_calls.append(request)
            return httpx.Response(
                201,
                json={
                    "id": "pred_crash_1",
                    "status": "starting",
                    "urls": {"get": f"{API_REPLICATE}/predictions/pred_crash_1"},
                },
            )
        if request.method == "GET" and url == f"{API_REPLICATE}/predictions/pred_crash_1":
            get_pred_calls.append(request)
            if crash_first_poll["armed"]:
                crash_first_poll["armed"] = False
                raise RuntimeError("simulated worker OOM crash after provider accepted prediction")
            return httpx.Response(
                200,
                json={"id": "pred_crash_1", "status": "succeeded", "output": [REPLICATE_IMG_URL]},
            )
        if request.method == "GET" and url == REPLICATE_IMG_URL:
            return httpx.Response(200, content=b"\xff\xd8\xff\xd9")
        raise AssertionError(f"unexpected request {request.method} {url}")

    # Worker 1 crashes AFTER Replicate created pred_crash_1 and BEFORE settlement!
    http1 = httpx.Client(transport=httpx.MockTransport(handler))
    budget1 = CostBudget(0.01, tenant_id=tid, job_id=job_id, provider="replicate")
    client1 = ReplicateClient("tok", client=http1, poll_interval_s=0.0, sleep=lambda _: None)
    provider1 = ReplicateImageProvider(client1, budget1, price_per_image=0.003)

    with pytest.raises(RuntimeError, match="simulated worker OOM crash"):
        provider1.fetch("ocean sunset", 0, tmp_path, 1080, 1920)
    http1.close()

    # Verify DB persisted the reservation AND provider_request_id before the crash.
    rows_after_crash = _provider_rows(tenant_id, job_id)
    assert len(rows_after_crash) == 1
    assert rows_after_crash[0].state == "reserved"
    assert rows_after_crash[0].provider_request_id == "pred_crash_1"
    assert len(post_calls) == 1

    # Worker 2 restarts fresh (new CostBudget, no in-memory state) and runs the same scene.
    http2 = httpx.Client(transport=httpx.MockTransport(handler))
    budget2 = CostBudget(0.01, tenant_id=tid, job_id=job_id, provider="replicate")
    client2 = ReplicateClient("tok", client=http2, poll_interval_s=0.0, sleep=lambda _: None)
    provider2 = ReplicateImageProvider(client2, budget2, price_per_image=0.003)

    result = provider2.fetch("ocean sunset", 0, tmp_path, 1080, 1920)
    http2.close()

    assert result.path.exists()
    # Must NOT have sent a second POST to Replicate!
    assert len(post_calls) == 1
    assert len(get_pred_calls) == 2
    rows_after_restart = _provider_rows(tenant_id, job_id)
    assert len(rows_after_restart) == 1
    assert rows_after_restart[0].id == rows_after_crash[0].id
    assert rows_after_restart[0].state == "settled"
    assert rows_after_restart[0].actual_micros == 3000
    assert rows_after_restart[0].provider_request_id == "pred_crash_1"
    assert budget2.spent_usd == pytest.approx(0.003)


def test_fal_crash_after_submit_reconciles_on_restart_without_double_billing(database, make_tenant, tmp_path):
    tenant_id, _ = make_tenant("fal-crash")
    tid = uuid.UUID(tenant_id)
    job_id = _make_job(tenant_id, "Fal Crash")

    post_calls: list[httpx.Request] = []
    crash_first_status = {"armed": True}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url == FAL_SUBMIT:
            post_calls.append(request)
            return httpx.Response(
                200,
                json={"request_id": "fal-req-1", "status_url": FAL_STATUS, "response_url": FAL_RESULT},
            )
        if request.method == "GET" and url == FAL_STATUS:
            if crash_first_status["armed"]:
                crash_first_status["armed"] = False
                raise RuntimeError("simulated fal worker crash")
            return httpx.Response(200, json={"status": "COMPLETED"})
        if request.method == "GET" and url == FAL_RESULT:
            return httpx.Response(200, json={"images": [{"url": FAL_IMG_URL, "content_type": "image/png"}]})
        if request.method == "GET" and url == FAL_IMG_URL:
            return httpx.Response(200, content=b"\x89PNG-fake")
        raise AssertionError(f"unexpected request {request.method} {url}")

    http1 = httpx.Client(transport=httpx.MockTransport(handler))
    budget1 = CostBudget(0.01, tenant_id=tid, job_id=job_id, provider="fal")
    provider1 = FalImageProvider(FalClient("k", client=http1, poll_interval_s=0.0, sleep=lambda _: None), budget1)
    with pytest.raises(RuntimeError, match="simulated fal worker crash"):
        provider1.fetch("mountain lake", 0, tmp_path, 1080, 1920)
    http1.close()

    assert len(post_calls) == 1
    rows_mid = _provider_rows(tenant_id, job_id)
    assert len(rows_mid) == 1 and rows_mid[0].state == "reserved" and rows_mid[0].provider_request_id == "fal-req-1"

    http2 = httpx.Client(transport=httpx.MockTransport(handler))
    budget2 = CostBudget(0.01, tenant_id=tid, job_id=job_id, provider="fal")
    provider2 = FalImageProvider(FalClient("k", client=http2, poll_interval_s=0.0, sleep=lambda _: None), budget2)
    result = provider2.fetch("mountain lake", 0, tmp_path, 1080, 1920)
    http2.close()

    assert result.path.exists()
    assert len(post_calls) == 1
    rows_end = _provider_rows(tenant_id, job_id)
    assert len(rows_end) == 1 and rows_end[0].state == "settled" and rows_end[0].id == rows_mid[0].id


def test_reconcile_job_entries_resolves_unknown_outcomes_on_restart(database, make_tenant):
    tenant_id, _ = make_tenant("reconcile-sweep")
    tid = uuid.UUID(tenant_id)
    job_id = _make_job(tenant_id, "Sweep Job")

    budget = CostBudget(0.50, tenant_id=tid, job_id=job_id, provider="replicate")
    r1 = budget.reserve(0.05, "scene-0", idempotency_key="sweep:0")
    budget.record_request(r1, "pred_done_1")
    r2 = budget.reserve(0.05, "scene-1", idempotency_key="sweep:1")
    budget.mark_uncertain(r2, "network drop", provider_request_id="pred_failed_2")

    def probe(res: Reservation) -> ReconcileOutcome:
        if res.provider_request_id == "pred_done_1":
            return ReconcileOutcome(status="succeeded", actual_usd=0.04, provider_request_id="pred_done_1")
        return ReconcileOutcome(status="failed_unbilled", note="provider canceled")

    reconciled = reconcile_job_entries(tid, job_id, probe)
    assert [r.state for r in reconciled] == ["settled", "released"]
    assert budget.spent_usd == pytest.approx(0.04)


def test_director_restart_reuses_settled_call_without_billing_twice(database, make_tenant):
    class Out(BaseModel):
        headline: str

    calls: list[str] = []

    class CountingChat:
        def structured(self, step, model, system, user, schema, budget, temperature=0.2, images=None):
            calls.append(step)
            budget.check(step)
            budget.usage.append(Usage(step, model, 80, 20, 0.012, 0.05, provider_request_id="or_gen_123"))
            return schema.model_validate({"headline": "Tides"})

    tenant_id, _ = make_tenant("director-restart")
    tid = uuid.UUID(tenant_id)
    job_id = _make_job(tenant_id, "Director Restart")
    cfg = DirectorConfig(models={"writer": "anthropic/claude-haiku-5.5"}, max_usd=0.20)

    # First worker completes the LLM call and persists reply + provider_request_id.
    ledger1 = CostBudget(0.20, tenant_id=tid, job_id=job_id, provider="director")
    dir1 = Director(CountingChat(), cfg, ResearchBudget(0.20, 60.0, ledger=ledger1))
    out1 = dir1.ask("script", "writer", "sys", "write about tides", Out)
    assert out1.headline == "Tides"
    assert len(calls) == 1

    # Second worker restarts with empty in-memory state and runs the same step -> reuses settled ledger entry.
    ledger2 = CostBudget(0.20, tenant_id=tid, job_id=job_id, provider="director")
    dir2 = Director(CountingChat(), cfg, ResearchBudget(0.20, 60.0, ledger=ledger2))
    out2 = dir2.ask("script", "writer", "sys", "write about tides", Out)
    assert out2.headline == "Tides"
    assert len(calls) == 1
    rows = _provider_rows(tenant_id, job_id)
    assert len(rows) == 1
    assert rows[0].provider_request_id == "or_gen_123"
    assert rows[0].actual_micros == 12_000


# ---------- Exit Gate 3: Retries reuse the reservation and the idempotency key ----------


def test_retry_reuses_reservation_and_idempotency_key_within_exact_cap(database, make_tenant, tmp_path):
    tenant_id, _ = make_tenant("retry-reuse")
    tid = uuid.UUID(tenant_id)
    job_id = _make_job(tenant_id, "Retry Job")

    seen_keys: list[str | None] = []
    fail_first = {"armed": True}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url == CREATE_REPLICATE_IMAGE:
            seen_keys.append(request.headers.get("Idempotency-Key"))
            if fail_first["armed"]:
                fail_first["armed"] = False
                raise httpx.ConnectError("transient network failure before provider accepted request")
            return httpx.Response(
                201,
                json={"id": "pred_retry_ok", "status": "succeeded", "output": [REPLICATE_IMG_URL]},
            )
        if request.method == "GET" and url == REPLICATE_IMG_URL:
            return httpx.Response(200, content=b"\xff\xd8\xff\xd9")
        raise AssertionError(f"unexpected {request.method} {url}")

    # Cap is EXACTLY $0.003 (room for ONE reservation only, never two!).
    http1 = httpx.Client(transport=httpx.MockTransport(handler))
    budget1 = CostBudget(0.003, tenant_id=tid, job_id=job_id, provider="replicate")
    provider1 = ReplicateImageProvider(
        ReplicateClient("tok", client=http1, poll_interval_s=0.0, sleep=lambda _: None),
        budget1,
        price_per_image=0.003,
    )
    with pytest.raises(ProviderError) as exc_info:
        provider1.fetch("desert dunes", 0, tmp_path, 1080, 1920)
    http1.close()
    assert exc_info.value.retryable is True

    mid_rows = _provider_rows(tenant_id, job_id)
    assert len(mid_rows) == 1
    assert mid_rows[0].state == "reserved"
    assert mid_rows[0].attempts == 1
    assert mid_rows[0].provider_request_id is None

    # Retry on a fresh worker/CostBudget instance: MUST reuse the exact same reservation and idempotency key!
    http2 = httpx.Client(transport=httpx.MockTransport(handler))
    budget2 = CostBudget(0.003, tenant_id=tid, job_id=job_id, provider="replicate")
    provider2 = ReplicateImageProvider(
        ReplicateClient("tok", client=http2, poll_interval_s=0.0, sleep=lambda _: None),
        budget2,
        price_per_image=0.003,
    )
    result = provider2.fetch("desert dunes", 0, tmp_path, 1080, 1920)
    http2.close()

    assert result.path.exists()
    assert len(seen_keys) == 2
    assert seen_keys[0] is not None and seen_keys[0] == seen_keys[1]

    final_rows = _provider_rows(tenant_id, job_id)
    assert len(final_rows) == 1
    assert final_rows[0].id == mid_rows[0].id
    assert final_rows[0].attempts == 2
    assert final_rows[0].state == "settled"
    assert final_rows[0].provider_request_id == "pred_retry_ok"
    assert budget2.spent_usd == pytest.approx(0.003)


def test_idempotency_conflict_rejects_mismatched_inputs(database, make_tenant):
    tenant_id, _ = make_tenant("idem-conflict")
    tid = uuid.UUID(tenant_id)
    job_id = _make_job(tenant_id, "Conflict Job")
    budget = CostBudget(0.50, tenant_id=tid, job_id=job_id, provider="replicate")
    budget.reserve(0.01, "scene-0", idempotency_key="fixed-key", input_hash="aaa111")
    with pytest.raises(ProviderError, match="inputs changed"):
        budget.reserve(0.01, "scene-0", idempotency_key="fixed-key", input_hash="bbb222")


# ---------- Exit Gate 4: Tenant isolation & HTTP API ----------


def test_tenant_isolation_for_caps_idempotency_and_api(client, make_tenant, monkeypatch):
    monkeypatch.setenv("VS_PROVIDER_TENANT_MONTHLY_BUDGET_USD", "0.10")
    get_settings.cache_clear()

    tenant_a, headers_a = make_tenant("tenant-a")
    tenant_b, headers_b = make_tenant("tenant-b")
    tid_a, tid_b = uuid.UUID(tenant_a), uuid.UUID(tenant_b)
    job_a, job_b = _make_job(tenant_a, "A"), _make_job(tenant_b, "B")

    budget_a = CostBudget(0.50, tenant_id=tid_a, job_id=job_a, tenant_max_usd=0.10, provider="replicate")
    budget_b = CostBudget(0.50, tenant_id=tid_b, job_id=job_b, tenant_max_usd=0.10, provider="replicate")

    # Tenant A spends up to its cap using key "shared-key".
    res_a = budget_a.reserve(0.09, "scene-0", idempotency_key="shared-key")
    budget_a.mark_uncertain(res_a, "timeout after dispatch", provider_request_id="pred_a_1")
    with pytest.raises(BudgetCapExceeded) as denied:
        budget_a.reserve(0.02, "scene-1", idempotency_key="key-a-2")
    assert denied.value.scope == "tenant"

    # Tenant B is completely unaffected by Tenant A's cap AND can reuse the exact same idempotency key string.
    res_b = budget_b.reserve(0.08, "scene-0", idempotency_key="shared-key")
    assert res_b.reused is False
    assert res_b.entry_id != res_a.entry_id
    budget_b.settle(res_b, 0.05, provider_request_id="pred_b_1")

    # HTTP API: each tenant sees only its own summary and reservations.
    sum_a = client.get("/v1/budget/summary", headers=headers_a)
    assert sum_a.status_code == 200
    body_a = sum_a.json()
    assert body_a["uncertain_usd"] == pytest.approx(0.09)
    assert body_a["charged_usd"] == pytest.approx(0.09)
    assert body_a["remaining_tenant_usd"] == pytest.approx(0.01)
    assert body_a["unresolved_count"] == 1

    sum_b = client.get("/v1/budget/summary", headers=headers_b)
    assert sum_b.status_code == 200
    body_b = sum_b.json()
    assert body_b["settled_usd"] == pytest.approx(0.05)
    assert body_b["charged_usd"] == pytest.approx(0.05)
    assert body_b["unresolved_count"] == 0

    list_b = client.get("/v1/budget/reservations", headers=headers_b).json()
    assert [row["id"] for row in list_b] == [str(res_b.entry_id)]

    # Cross-tenant show and reconcile return 404 (never leak existence).
    assert client.get(f"/v1/budget/reservations/{res_a.entry_id}", headers=headers_b).status_code == 404
    assert (
        client.post(
            f"/v1/budget/reservations/{res_a.entry_id}/reconcile",
            json={"actual_usd": 0.0, "note": "cross-tenant attempt"},
            headers=headers_b,
        ).status_code
        == 404
    )

    # Provider ledger entries must NOT leak into Claude's agent budget summary.
    agent_costs_a = client.get("/v1/agent/costs", headers=headers_a).json()
    assert agent_costs_a["claude"]["model_calls"] == 0
    assert agent_costs_a["claude"]["charged_usd"] == 0

    # Tenant A reconciles its own uncertain entry -> drops charged spend from $0.09 to $0.03 and frees $0.06 cap.
    rec = client.post(
        f"/v1/budget/reservations/{res_a.entry_id}/reconcile",
        json={"actual_usd": 0.03, "note": "replicate console invoice"},
        headers=headers_a,
    )
    assert rec.status_code == 200, rec.text
    rec_body = rec.json()
    assert rec_body["state"] == "settled"
    assert rec_body["charged_usd"] == pytest.approx(0.03)
    assert rec_body["note"] == "reconciled: replicate console invoice"

    # Reconciling again returns 409 Conflict.
    again = client.post(
        f"/v1/budget/reservations/{res_a.entry_id}/reconcile",
        json={"release": True, "note": "second try"},
        headers=headers_a,
    )
    assert again.status_code == 409

    # Freed cap now allows Tenant A to reserve $0.05!
    res_a2 = budget_a.reserve(0.05, "scene-after-reconcile", idempotency_key="key-a-after")
    assert res_a2.state == "reserved"


def test_reconcile_refuses_active_non_stale_reservation_and_accepts_stale(client, make_tenant):
    tenant_id, headers = make_tenant("stale-reconcile")
    tid = uuid.UUID(tenant_id)
    job_id = _make_job(tenant_id, "Stale Job")
    budget = CostBudget(0.50, tenant_id=tid, job_id=job_id, provider="replicate")
    res = budget.reserve(0.05, "in-flight", idempotency_key="stale-key")

    # Fresh active reservation cannot be reconciled yet (409).
    early = client.post(
        f"/v1/budget/reservations/{res.entry_id}/reconcile",
        json={"release": True, "note": "too early"},
        headers=headers,
    )
    assert early.status_code == 409
    assert "still be running" in early.json()["detail"]

    # Backdate created_at/updated_at past stale threshold -> now reconciliation succeeds!
    with session_scope() as db:
        entry = db.get(AgentLedgerEntry, res.entry_id)
        old = utcnow() - timedelta(hours=1)
        entry.created_at = old
        entry.updated_at = old

    ok = client.post(
        f"/v1/budget/reservations/{res.entry_id}/reconcile",
        json={"release": True, "note": "dead worker confirmed unbilled"},
        headers=headers,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["state"] == "released"
    assert ok.json()["charged_usd"] == 0.0
    assert budget.spent_usd == 0.0


def test_budget_api_validation_errors(client, make_tenant):
    _, headers = make_tenant("budget-validation")
    assert client.get("/v1/budget/summary", params={"month": "bad"}, headers=headers).status_code == 422
    assert client.get("/v1/budget/reservations", params={"month": "2026-99"}, headers=headers).status_code == 422
    fake_id = str(uuid.uuid4())
    # Neither actual_usd nor release
    assert (
        client.post(f"/v1/budget/reservations/{fake_id}/reconcile", json={"note": "x"}, headers=headers).status_code
        == 422
    )
    # Both actual_usd and release
    assert (
        client.post(
            f"/v1/budget/reservations/{fake_id}/reconcile",
            json={"actual_usd": 0.01, "release": True, "note": "x"},
            headers=headers,
        ).status_code
        == 422
    )
    # Negative actual_usd
    assert (
        client.post(
            f"/v1/budget/reservations/{fake_id}/reconcile",
            json={"actual_usd": -0.5, "note": "x"},
            headers=headers,
        ).status_code
        == 422
    )
