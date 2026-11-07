import logging

import httpx

from collab_gateway.client import HubClient
from collab_hub.api import create_app
from collab_hub.config import Settings

KEY = "SECRETKEY-abc"


def client(**kw):
    app = create_app(settings=Settings(**kw))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub")


def open_body(label="a"):
    return {"topic": "t", "brief": "b", "label": label}


async def test_no_keys_configured_needs_no_header():
    async with client() as c:
        assert (await c.post("/v1/rooms", json=open_body())).status_code == 200


async def test_missing_or_invalid_key_is_401_on_open_and_join():
    async with client(api_keys=f"{KEY},other") as c:
        assert (await c.post("/v1/rooms", json=open_body())).status_code == 401
        bad = await c.post("/v1/rooms", json=open_body(), headers={"X-API-Key": "nope"})
        assert (bad.status_code, bad.json()) == (401, {"error": "unauthorized"})
        o = await c.post("/v1/rooms", json=open_body(), headers={"X-API-Key": KEY})
        assert o.status_code == 200
        inv = o.json()["invite"]
        assert (await c.post("/v1/rooms/join", json={"invite": inv, "label": "b"})).status_code == 401
        ok = await c.post("/v1/rooms/join", json={"invite": inv, "label": "b"}, headers={"X-API-Key": "other"})
        assert ok.status_code == 200


async def test_room_quota_per_key_and_slot_freed_on_close():
    async with client(api_keys="k1,k2", rooms_per_key=2) as c:
        h1, h2 = {"X-API-Key": "k1"}, {"X-API-Key": "k2"}
        r1 = await c.post("/v1/rooms", json=open_body(), headers=h1)
        await c.post("/v1/rooms", json=open_body(), headers=h1)
        third = await c.post("/v1/rooms", json=open_body(), headers=h1)
        assert (third.status_code, third.json()) == (429, {"error": "quota_exceeded"})
        assert (await c.post("/v1/rooms", json=open_body(), headers=h2)).status_code == 200
        leave = await c.post(f"/v1/rooms/{r1.json()['room_id']}/leave",
                             headers={"Authorization": f"Bearer {r1.json()['token']}"})
        assert leave.status_code == 200
        assert (await c.post("/v1/rooms", json=open_body(), headers=h1)).status_code == 200


async def test_key_value_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    async with client(api_keys=KEY) as c:
        await c.post("/v1/rooms", json=open_body(), headers={"X-API-Key": KEY})
        await c.post("/v1/rooms", json=open_body(), headers={"X-API-Key": "wrong-" + KEY})
    assert KEY not in caplog.text


async def test_gateway_client_sends_header_on_open_and_join():
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers.get("x-api-key")))
        return httpx.Response(200, json={})

    c = HubClient("http://hub", transport=httpx.MockTransport(handler), api_key=KEY)
    await c.open_room("t", "b", "alice")
    await c.join_room("code", "bob")
    assert seen == [("/v1/rooms", KEY), ("/v1/rooms/join", KEY)]
