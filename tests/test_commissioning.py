"""Commissioning (UPS-691 slice 1): synthetic evidence -> five revisable concepts -> approval -> dry-run handoff.

Ported from Spectanda VCA-WP001. Every evidence item here is SYNTHETIC fixture data, never channel analytics.
Real routes under /v1/commissioning, tenant auth from the API key, PostgreSQL via the shared test database.
"""

import json

from fastapi.testclient import TestClient

from tests.test_cli_more import _out, console, use_client  # noqa: F401  (pytest fixtures)
from video_studio import cli
from video_studio.api import app
from video_studio.client import Client, ClientConfig

RUNS = "/v1/commissioning/runs"
COMMISSIONS = "/v1/commissioning/commissions"


def _channel(client, headers, slug="wood-daily"):
    r = client.post("/v1/channels", headers=headers, json={"slug": slug, "name": "Wood Daily"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _run(client, headers, pid, fixture="synthetic-sufficient", count=5):
    return client.post(
        RUNS, headers=headers, json={"channel_profile_id": pid, "fixture_id": fixture, "requested_count": count}
    )


def _start(client, headers, pid, **kwargs):
    r = _run(client, headers, pid, **kwargs)
    assert r.status_code == 201, r.text
    return r.json()


def _decide(client, headers, cid, body):
    return client.post(f"/v1/commissioning/commissions/{cid}/decisions", headers=headers, json=body)


def _view(client, headers, cid):
    r = client.get(f"{COMMISSIONS}/{cid}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_sufficient_fixture_yields_five_distinct_sourced_concepts(client, make_tenant):
    from video_studio.commissioning import fixtures
    from video_studio.commissioning.hashing import content_hash

    tid, headers = make_tenant("comm-sufficient")
    pid = _channel(client, headers)
    r = _run(client, headers, pid)
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["produced_count"] == 5 and run["shortfall"] is None

    listed = client.get(COMMISSIONS, headers=headers, params={"run_id": run["run_id"]})
    assert listed.status_code == 200, listed.text
    commissions = listed.json()
    assert len(commissions) == 5
    assert len({c["topic_key"] for c in commissions}) == 5

    fixture_hash = {
        item["evidence_id"]: content_hash(fixtures.canonical_item(item)) for item in fixtures.SUFFICIENT_EVIDENCE
    }
    for c in commissions:
        assert c["current_revision"] == 1
        assert c["status"] == "ready_for_review"
        assert c["channel_profile_id"] == pid and c["profile_version"] == 1
        payload = c["revision"]["payload"]
        citations = payload["evidence_citations"]
        assert len(citations) >= 2
        for cite in citations:
            assert cite["content_hash"] == fixture_hash[cite["evidence_id"]]
            assert cite["classification"] == "synthetic"
            assert cite["source"].startswith(fixtures.SYNTHETIC_SOURCE)


def test_insufficient_fixture_reports_shortfall_without_fabrication(client, make_tenant):
    tid, headers = make_tenant("comm-shortfall")
    pid = _channel(client, headers)
    r = _run(client, headers, pid, fixture="synthetic-insufficient", count=5)
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["produced_count"] == 2
    assert run["shortfall"]["shortfall_count"] == 3
    unsupported = {u["topic_key"] for u in run["shortfall"]["unsupported_candidates"]}
    assert unsupported == {"small_shop", "first_project", "tool_mistakes"}

    listed = client.get(COMMISSIONS, headers=headers, params={"run_id": run["run_id"]}).json()
    assert len(listed) == 2
    assert {c["topic_key"] for c in listed}.isdisjoint(unsupported)


def test_revision_and_approval_hash_binding(client, make_tenant):
    tid, headers = make_tenant("comm-binding")
    pid = _channel(client, headers)
    commissions = _start(client, headers, pid)["commissions"]
    cid = commissions[0]["commission_id"]
    h1 = commissions[0]["revision"]["content_hash"]

    revised = _decide(
        client,
        headers,
        cid,
        {
            "decision": "revise",
            "revision": 1,
            "content_hash": h1,
            "notes": "tighter hook",
            "changes": {"hook": "A sharper hook for the sharpening video."},
        },
    )
    assert revised.status_code == 201, revised.text
    view = _view(client, headers, cid)
    assert view["current_revision"] == 2
    assert view["revision"]["status"] == "draft"
    assert {r["revision"]: r["status"] for r in view["revisions"]} == {1: "superseded", 2: "draft"}
    h2 = view["revision"]["content_hash"]
    assert h2 != h1

    stale = _decide(client, headers, cid, {"decision": "approve", "revision": 1, "content_hash": h1, "notes": "ok"})
    assert stale.status_code == 409
    mutated = "0" * 64 if h2 != "0" * 64 else "1" * 64
    wrong_hash = _decide(client, headers, cid, {"decision": "approve", "revision": 2, "content_hash": mutated})
    assert wrong_hash.status_code == 409
    before_submit = _decide(client, headers, cid, {"decision": "approve", "revision": 2, "content_hash": h2})
    assert before_submit.status_code == 409

    submitted = client.post(f"/v1/commissioning/commissions/{cid}/revisions/2/submit", headers=headers)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "ready_for_review"

    approved = _decide(client, headers, cid, {"decision": "approve", "revision": 2, "content_hash": h2, "notes": "go"})
    assert approved.status_code == 201, approved.text
    assert _view(client, headers, cid)["status"] == "approved"

    brief = client.get(f"{COMMISSIONS}/{cid}/brief", headers=headers)
    assert brief.status_code == 200, brief.text
    body = brief.json()
    assert body["payload"]["publication_authorized"] is False
    assert body["payload"]["approved_revision"] == 2
    assert body["payload"]["approved_revision_hash"] == h2
    assert body["payload"]["hook"] == "A sharper hook for the sharpening video."


def test_decision_and_dispatch_idempotency(client, make_tenant):
    tid, headers = make_tenant("comm-idem")
    pid = _channel(client, headers)
    commissions = _start(client, headers, pid)["commissions"]
    cid, other = commissions[0]["commission_id"], commissions[1]["commission_id"]
    h1 = commissions[0]["revision"]["content_hash"]

    approve = {"decision": "approve", "revision": 1, "content_hash": h1, "notes": "ok"}
    first = _decide(client, headers, cid, approve)
    assert first.status_code == 201, first.text
    replay = _decide(client, headers, cid, approve)
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent"] is True
    assert replay.json()["decision_id"] == first.json()["decision_id"]
    assert _decide(client, headers, cid, {**approve, "decision": "reject"}).status_code == 409

    bh = client.get(f"{COMMISSIONS}/{cid}/brief", headers=headers).json()["brief_hash"]
    key = {"Idempotency-Key": "idem-key-1"}
    dispatch_url = f"/v1/commissioning/commissions/{cid}/dispatch"
    body = {"producer": "dry_run", "brief_hash": bh}
    receipt = client.post(dispatch_url, headers={**headers, **key}, json=body)
    assert receipt.status_code == 201, receipt.text
    assert receipt.json()["dry_run"] is True and receipt.json()["downstream_job_id"] is None
    again = client.post(dispatch_url, headers={**headers, **key}, json=body)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert again.json()["receipt_id"] == receipt.json()["receipt_id"]

    other_producer = client.post(
        dispatch_url, headers={**headers, **key}, json={"producer": "filmfusion_job", "brief_hash": bh}
    )
    assert other_producer.status_code == 409
    other_commission = client.post(
        f"/v1/commissioning/commissions/{other}/dispatch", headers={**headers, **key}, json=body
    )
    assert other_commission.status_code == 409


def test_tenant_isolation_and_cli_roundtrip(client, make_tenant, monkeypatch, console, use_client):  # noqa: F811
    tid_a, headers_a = make_tenant("comm-tenant-a")
    tid_b, headers_b = make_tenant("comm-tenant-b")
    pid_a = _channel(client, headers_a)
    commissions = _start(client, headers_a, pid_a)["commissions"]
    cid = commissions[0]["commission_id"]
    h1 = commissions[0]["revision"]["content_hash"]

    assert client.get(f"{COMMISSIONS}/{cid}", headers=headers_b).status_code == 404
    assert (
        _decide(client, headers_b, cid, {"decision": "approve", "revision": 1, "content_hash": h1}).status_code == 404
    )
    assert client.get(f"{COMMISSIONS}/{cid}/brief", headers=headers_b).status_code == 404
    dispatch = client.post(
        f"/v1/commissioning/commissions/{cid}/dispatch",
        headers={**headers_b, "Idempotency-Key": "cross-tenant"},
        json={"producer": "dry_run", "brief_hash": "0" * 64},
    )
    assert dispatch.status_code == 404
    assert client.get(COMMISSIONS, headers=headers_b).json() == []
    assert _run(client, headers_b, pid_a).status_code == 404

    # CLI roundtrip, end to end, against the same app through TestClient (tenant A's key).
    with TestClient(app, headers=headers_a) as tc:
        monkeypatch.setattr(cli, "_client", lambda: Client(ClientConfig("http://testserver", "unused"), http=tc))

        def run_cli(*args: str) -> tuple[int, str]:
            _out(console)  # drain anything an earlier command left in the recording console
            rc = cli.main(["commissioning", *args])
            return rc, _out(console)

        rc, out = run_cli("run", "--channel", pid_a, "--fixture", "synthetic-sufficient")
        assert rc == 0, out
        run = json.loads(out)
        assert len(run["commissions"]) == 5
        cid = run["commissions"][0]["commission_id"]
        h1 = run["commissions"][0]["revision"]["content_hash"]

        rc, out = run_cli("list", "--run", run["run_id"])
        assert rc == 0 and cid in out

        rc, out = run_cli("show", cid)
        assert rc == 0 and json.loads(out)["current_revision"] == 1

        rc, out = run_cli("revise", cid, "--revision", "1", "--hash", h1, "--hook", "CLI hook")
        assert rc == 0, out
        h2 = json.loads(out)["new_revision"]["content_hash"]

        rc, _ = run_cli("approve", cid, "--revision", "1", "--hash", h1)  # stale revision: refused
        assert rc == 1

        rc, out = run_cli("submit", cid, "--revision", "2")
        assert rc == 0, out
        rc, out = run_cli("approve", cid, "--revision", "2", "--hash", h2)
        assert rc == 0, out

        rc, out = run_cli("brief", cid)
        assert rc == 0, out
        brief = json.loads(out)
        assert brief["payload"]["hook"] == "CLI hook"
        assert brief["payload"]["publication_authorized"] is False

        dispatch = ["dispatch", cid, "--brief-hash", brief["brief_hash"], "--idempotency-key", "cli-key-1"]
        rc, out = run_cli(*dispatch)
        assert rc == 0, out
        receipt = json.loads(out)
        assert receipt["replayed"] is False and receipt["dry_run"] is True

        rc, out = run_cli(*dispatch)
        assert rc == 0, out
        assert json.loads(out)["receipt_id"] == receipt["receipt_id"]
        assert json.loads(out)["replayed"] is True

        rc, out = run_cli("receipt", receipt["receipt_id"])
        assert rc == 0 and json.loads(out)["receipt_id"] == receipt["receipt_id"]
