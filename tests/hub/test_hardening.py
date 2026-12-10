import hmac

import httpx

from collab_hub.api import create_app
from collab_hub.config import Settings


def client(**kw):
    app = create_app(settings=Settings(**kw))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub")


def open_body(label="a"):
    return {"topic": "t", "brief": "b", "label": label}


def key(k):
    return {"X-API-Key": k}


async def open_room(c, k):
    return await c.post("/v1/rooms", json=open_body(), headers=key(k))


async def join(c, invite, k, **headers):
    return await c.post("/v1/rooms/join", json={"invite": invite, "label": "b"},
                        headers={**key(k), **headers})


# ---- constant-time key check

async def test_api_key_is_checked_with_constant_time_compare(monkeypatch):
    seen = []
    real = hmac.compare_digest

    def spy(a, b):
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    async with client(api_keys="k1,k2") as c:
        assert (await open_room(c, "k2")).status_code == 200
        assert (await open_room(c, "nope")).status_code == 401
    assert seen


# ---- joined rooms count against the quota

async def test_joined_rooms_count_against_the_joiners_quota():
    async with client(api_keys="host,guest", rooms_per_key=1) as c:
        first = (await open_room(c, "host")).json()
        assert (await join(c, first["invite"], "guest")).status_code == 200
        full = await open_room(c, "guest")
        assert (full.status_code, full.json()) == (429, {"error": "quota_exceeded"})


async def test_join_over_quota_is_refused_and_invite_stays_usable():
    async with client(api_keys="host,guest,other", rooms_per_key=1) as c:
        await open_room(c, "guest")
        invite = (await open_room(c, "host")).json()["invite"]
        refused = await join(c, invite, "guest")
        assert (refused.status_code, refused.json()) == (429, {"error": "quota_exceeded"})
        assert (await join(c, invite, "other")).status_code == 200


async def test_joining_your_own_room_is_not_counted_twice():
    async with client(api_keys="solo", rooms_per_key=1) as c:
        invite = (await open_room(c, "solo")).json()["invite"]
        assert (await join(c, invite, "solo")).status_code == 200


# ---- per-IP rate limits

async def test_repeated_bad_keys_block_the_ip():
    async with client(api_keys="k1", ip_failures_per_min=3) as c:
        for _ in range(3):
            assert (await open_room(c, "guess")).status_code == 401
        blocked = await open_room(c, "k1")
        assert (blocked.status_code, blocked.json()) == (429, {"error": "rate_limited"})


async def test_repeated_bad_invites_block_the_ip():
    async with client(api_keys="k1", ip_failures_per_min=3) as c:
        for _ in range(3):
            assert (await join(c, "guess", "k1")).status_code == 404
        assert (await join(c, "guess", "k1")).status_code == 429


async def test_total_requests_per_ip_are_capped_but_healthz_is_not():
    async with client(ip_rate_limit_per_min=3) as c:
        for _ in range(3):
            assert (await c.post("/v1/rooms", json=open_body())).status_code == 200
        assert (await c.post("/v1/rooms", json=open_body())).status_code == 429
        for _ in range(5):
            assert (await c.get("/healthz")).status_code == 200


async def test_configured_header_separates_clients_behind_a_proxy():
    async with client(api_keys="k1", ip_failures_per_min=1, client_ip_header="Fly-Client-IP") as c:
        a, b = {"Fly-Client-IP": "1.1.1.1"}, {"Fly-Client-IP": "2.2.2.2"}
        assert (await join(c, "guess", "k1", **a)).status_code == 404
        assert (await join(c, "guess", "k1", **a)).status_code == 429
        assert (await join(c, "guess", "k1", **b)).status_code == 404


async def test_header_is_ignored_unless_configured():
    async with client(api_keys="k1", ip_failures_per_min=1) as c:
        assert (await join(c, "guess", "k1", **{"Fly-Client-IP": "1.1.1.1"})).status_code == 404
        assert (await join(c, "guess", "k1", **{"Fly-Client-IP": "2.2.2.2"})).status_code == 429


def test_limiter_window_expires_and_idle_ips_are_forgotten():
    from collab_hub.ratelimit import IpLimiter

    now = [0.0]
    lim = IpLimiter(per_min=100, failures_per_min=1, clock=lambda: now[0])
    assert lim.allow("a")
    lim.fail("a")
    assert not lim.allow("a")
    now[0] = 61.0
    lim.prune()
    assert not lim._requests and not lim._failures
    assert lim.allow("a")
