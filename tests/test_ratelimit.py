import logging
import os
import threading
import time

import pytest
import redis
import redis.exceptions

from video_studio.ratelimit import LIMITS, Limit, MemoryRateLimiter, RedisRateLimiter, Verdict

REDIS_URL = os.environ.get("VS_TEST_REDIS_URL")


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.t

    def advance(self, dt: float) -> None:
        with self._lock:
            self.t += dt


def test_memory_burst_then_deny_with_retry_after():
    clock = FakeClock()
    rl = MemoryRateLimiter(clock)
    limit = Limit(capacity=3, refill_per_s=0.5)
    for _ in range(3):
        assert rl.hit("k", limit).allowed
    v = rl.hit("k", limit)
    assert not v.allowed
    assert v.remaining == 0
    # deficit 1 token at 0.5/s -> 2 s
    assert v.retry_after_s == 2


def test_memory_refill_over_time():
    clock = FakeClock()
    rl = MemoryRateLimiter(clock)
    limit = Limit(capacity=2, refill_per_s=4.0)
    assert rl.hit("k", limit).allowed
    assert rl.hit("k", limit).allowed
    denied = rl.hit("k", limit)
    assert not denied.allowed
    clock.advance(0.25)  # 1 token refilled
    v = rl.hit("k", limit)
    assert v.allowed
    assert v.remaining == 0
    clock.advance(1.0)  # full refill
    assert rl.hit("k", limit, cost=2).allowed


def test_memory_cost_greater_than_one():
    clock = FakeClock()
    rl = MemoryRateLimiter(clock)
    limit = Limit(capacity=5, refill_per_s=1.0)
    first = rl.hit("k", limit, cost=3)
    assert first.allowed and first.remaining == 2
    assert rl.hit("k", limit).remaining == 1
    clock.advance(4.0)  # 1 + 4 tokens = capacity
    v = rl.hit("k", limit, cost=5)
    assert v.allowed
    denied = rl.hit("k", limit)
    assert not denied.allowed
    assert denied.retry_after_s == 1


def test_memory_keys_independent():
    clock = FakeClock()
    rl = MemoryRateLimiter(clock)
    limit = Limit(capacity=1, refill_per_s=1.0)
    assert rl.hit("a", limit).allowed
    assert not rl.hit("a", limit).allowed
    assert rl.hit("b", limit).allowed


@pytest.mark.skipif(not REDIS_URL, reason="VS_TEST_REDIS_URL not set")
class TestRedis:
    @pytest.fixture()
    def limiter(self):
        client = redis.Redis.from_url(REDIS_URL)
        client.flushdb()
        yield RedisRateLimiter(client, prefix="test:rl:")
        client.flushdb()

    def test_burst_deny_refill(self, limiter):
        limit = Limit(capacity=3, refill_per_s=1.0)
        for _ in range(3):
            assert limiter.hit("k", limit).allowed
        denied = limiter.hit("k", limit)
        assert not denied.allowed
        assert denied.remaining == 0
        assert denied.retry_after_s == 1
        time.sleep(1.1)
        v = limiter.hit("k", limit)
        assert v.allowed
        # expiry keys exist until full refill
        assert limiter._client.exists("test:rl:k")

    def test_ttl_set(self, limiter):
        limit = Limit(capacity=2, refill_per_s=1.0)
        limiter.hit("k", limit)
        ttl = limiter._client.pttl("test:rl:k")
        assert 900 <= ttl <= 3000  # read a few ms after PEXPIRE ran

    def test_fail_open(self):
        client = redis.Redis(host="127.0.0.1", port=1, socket_timeout=0.2)
        rl = RedisRateLimiter(client)
        limit = Limit(2, 0.5)
        assert rl.hit("k", limit).allowed
        assert rl.hit("k", limit).allowed
        denied = rl.hit("k", limit)
        assert not denied.allowed and denied.remaining == 0 and denied.retry_after_s >= 1


class _ToggleRedisScript:
    def __init__(self) -> None:
        self.down = True
        self.calls = 0

    def __call__(self, *, keys, args, client):
        self.calls += 1
        if self.down:
            raise redis.exceptions.ConnectionError("redis unreachable")
        return [1, 9, 0]


class _FakeRedisClient:
    def __init__(self, script: _ToggleRedisScript) -> None:
        self._script = script

    def register_script(self, _lua: str) -> _ToggleRedisScript:
        return self._script


def test_redis_outage_default_constructor_denies_past_capacity():
    script = _ToggleRedisScript()
    rl = RedisRateLimiter(_FakeRedisClient(script))
    limit = Limit(capacity=2, refill_per_s=0.1)
    assert rl.hit("key-default", limit).allowed
    assert rl.hit("key-default", limit).allowed
    denied = rl.hit("key-default", limit)
    assert not denied.allowed and denied.remaining == 0 and denied.retry_after_s >= 1


def test_redis_outage_falls_back_to_bounded_memory_bucket_and_recovers(caplog):
    clock = FakeClock()
    script = _ToggleRedisScript()
    rl = RedisRateLimiter(_FakeRedisClient(script), prefix="test:rl:", clock=clock, fallback_max_keys=8)
    limit = Limit(capacity=2, refill_per_s=0.5)

    with caplog.at_level(logging.WARNING, logger="video_studio.ratelimit"):
        v1 = rl.hit("key-a", limit)
        assert v1 == Verdict(True, 1, 0)

        clock.advance(1.0)  # +0.5 token -> 1.5 tokens before hit, 0.5 after; inside 60s log window
        v2 = rl.hit("key-a", limit)
        assert v2 == Verdict(True, 0, 0)

        v3 = rl.hit("key-a", limit)
        assert v3 == Verdict(False, 0, 1)

        clock.advance(1.0)  # +0.5 -> 1.0 token
        assert rl.hit("key-a", limit) == Verdict(True, 0, 0)
        assert not rl.hit("key-a", limit).allowed

        clock.advance(60.0)
        assert rl.hit("key-a", limit).allowed

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2

    # Once Redis recovers, hits go back through the Redis Lua script.
    script.down = False
    recovered = rl.hit("key-a", limit)
    assert recovered == Verdict(True, 9, 0)


def test_memory_limiter_bounds_key_cardinality_with_idle_sweep_and_lru_eviction():
    clock = FakeClock()
    rl = MemoryRateLimiter(clock, max_keys=3)
    limit = Limit(capacity=2, refill_per_s=1.0)

    assert rl.hit("k1", limit).allowed
    clock.advance(0.1)
    assert rl.hit("k2", limit).allowed
    clock.advance(0.1)
    assert rl.hit("k3", limit).allowed
    assert set(rl._tokens) == {"k1", "k2", "k3"}

    # All 3 buckets still below capacity -> inserting k4 evicts oldest-touched k1.
    clock.advance(0.1)
    assert rl.hit("k4", limit).allowed
    assert len(rl._tokens) == 3 and len(rl._ts) == 3
    assert set(rl._tokens) == {"k2", "k3", "k4"}

    # Advance so k2 and k3 fully refill, drain k4 to 0, then add k5 -> refilled keys swept, k4 preserved!
    clock.advance(5.0)
    assert rl.hit("k4", limit, cost=2) == Verdict(True, 0, 0)
    assert rl.hit("k5", limit).allowed
    assert "k4" in rl._tokens
    assert not rl.hit("k4", limit).allowed

    # Flood 200 distinct keys -> table never exceeds max_keys=3.
    for i in range(200):
        clock.advance(0.01)
        rl.hit(f"flood-{i}", limit)
        assert len(rl._tokens) <= 3 and len(rl._ts) <= 3


@pytest.mark.db
def test_api_returns_429_after_write_burst(client, make_tenant, monkeypatch):
    from video_studio import api
    from video_studio.ratelimit import Limit

    monkeypatch.setattr("video_studio.worker.enqueue", lambda job_id: None)
    monkeypatch.setitem(__import__("video_studio.ratelimit", fromlist=["LIMITS"]).LIMITS, "write", Limit(2, 0.01))
    monkeypatch.setattr(api, "_LIMITER", MemoryRateLimiter())
    _, h = make_tenant("burst", plan="business")
    codes = [client.post("/v1/jobs", json={"topic": f"burst {i}"}, headers=h).status_code for i in range(3)]
    assert codes[:2] == [202, 202] and codes[2] == 429
    r = client.post("/v1/jobs", json={"topic": "again"}, headers=h)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    assert client.get("/v1/jobs", headers=h).status_code == 200  # reads use their own bucket


@pytest.mark.parametrize(
    ("method", "path", "tier"),
    [
        ("GET", "/v1/jobs", "read"),
        ("HEAD", "/v1/jobs/abc", "read"),
        ("POST", "/v1/jobs", "write"),
        ("PATCH", "/v1/uploads/u1", "upload"),
        ("POST", "/v1/jobs/j1/exports", "export"),
        ("POST", "/v1/jobs/j1/edits", "export"),
        ("POST", "/v1/jobs/j1/translations", "export"),
        ("POST", "/v1/drafts/d1/render", "export"),
        ("POST", "/v1/batches", "export"),
        ("POST", "/v1/studio/projects/p1/compositions", "studio"),
        ("POST", "/v1/creative/renders", "studio"),
        ("POST", "/v1/creative/renders/estimate", "studio"),
        ("POST", "/v1/jobs/j1/cancel", "write"),
        ("GET", "/v1/jobs/j1/exports", "read"),
    ],
)
def test_tier_for_request(method, path, tier):
    from video_studio.ratelimit import tier_for

    assert tier_for(method, path) == tier


def test_export_tier_is_tighter_than_write():
    assert LIMITS["export"].capacity < LIMITS["write"].capacity
    assert LIMITS["export"].refill_per_s < LIMITS["write"].refill_per_s


@pytest.mark.db
def test_api_export_burst_is_limited_apart_from_writes(client, make_tenant, monkeypatch):
    from video_studio import api
    from video_studio.ratelimit import Limit

    monkeypatch.setitem(LIMITS, "export", Limit(1, 0.001))
    monkeypatch.setattr(api, "_LIMITER", MemoryRateLimiter())
    _, h = make_tenant("exp-burst", plan="business")
    codes = [client.post("/v1/jobs/none/exports", json={}, headers=h).status_code for _ in range(2)]
    assert codes[1] == 429 and codes[0] != 429
    assert client.post("/v1/jobs/none/cancel", headers=h).status_code != 429  # writes keep their own bucket


def test_public_agent_job_uses_the_native_studio_job_limit():
    from video_studio.ratelimit import tier_for

    native = tier_for("POST", "/v1/studio/projects/abc/instructions")
    assert native == "studio"
    assert tier_for("POST", "/v1/descript/jobs/agent/") == native
    assert tier_for("GET", "/v1/descript/jobs/agent") == "read"
