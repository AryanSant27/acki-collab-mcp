import logging

import httpx
import pytest

from collab_hub.api import create_app
from collab_hub.config import Settings


def make_client(db):
    app = create_app(settings=Settings(db_path=db, store="sqlite"))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub")


def auth(tok):
    return {"Authorization": f"Bearer {tok}"}


async def setup_room(c):
    o = (await c.post("/v1/rooms", json={"topic": "t", "brief": "b", "label": "alice"})).json()
    j = (await c.post("/v1/rooms/join", json={"invite": o["invite"], "label": "bob"})).json()
    return o, j


async def test_happy_path(tmp_path):
    async with make_client(str(tmp_path / "a.db")) as c:
        o, j = await setup_room(c)
        rid = o["room_id"]
        r = await c.post(f"/v1/rooms/{rid}/messages", json={"body": "hi 🎉", "kind": "proposal"},
                         headers=auth(o["token"]))
        assert r.status_code == 200
        p = await c.get(f"/v1/rooms/{rid}/messages", params={"since": 0, "timeout": 1},
                        headers=auth(j["token"]))
        assert p.json()["messages"][0]["body"] == "hi 🎉"
        r = await c.post(f"/v1/rooms/{rid}/conclude",
                         json={"outcome": "agreed", "resolution": "ok", "basis": "b"},
                         headers=auth(j["token"]))
        assert r.json()["outcome"] == "concluded"
        g = await c.get(f"/v1/rooms/{rid}/resolution", headers=auth(o["token"]))
        assert g.json()["text"] == "ok"
        r = await c.post(f"/v1/rooms/{rid}/messages", json={"body": "late"}, headers=auth(o["token"]))
        assert (r.status_code, r.json()) == (409, {"error": "room_closed"})


async def test_auth_failures_and_isolation(tmp_path):
    async with make_client(str(tmp_path / "a.db")) as c:
        o, j = await setup_room(c)
        other, _ = await setup_room(c)
        rid = o["room_id"]
        assert (await c.get(f"/v1/rooms/{rid}")).status_code == 401
        wrong_room = await c.get(f"/v1/rooms/{rid}", headers=auth(other["token"]))
        nonexistent = await c.get("/v1/rooms/nope", headers=auth(other["token"]))
        assert (wrong_room.status_code, wrong_room.json()) == (nonexistent.status_code, nonexistent.json())
        assert wrong_room.status_code == 404


async def test_healthz_and_oversize(tmp_path):
    async with make_client(str(tmp_path / "a.db")) as c:
        assert (await c.get("/healthz")).status_code == 200
        o, j = await setup_room(c)
        r = await c.post(f"/v1/rooms/{o['room_id']}/messages", json={"body": "x" * 49153},
                         headers=auth(o["token"]))
        assert r.status_code == 413


async def test_idempotency_key(tmp_path):
    async with make_client(str(tmp_path / "a.db")) as c:
        o, j = await setup_room(c)
        h = {**auth(o["token"]), "Idempotency-Key": "k1"}
        a = await c.post(f"/v1/rooms/{o['room_id']}/messages", json={"body": "once"}, headers=h)
        b = await c.post(f"/v1/rooms/{o['room_id']}/messages", json={"body": "once"}, headers=h)
        assert a.json()["id"] == b.json()["id"]


async def test_restart_persistence(tmp_path):
    db = str(tmp_path / "a.db")
    async with make_client(db) as c:
        o, j = await setup_room(c)
        await c.post(f"/v1/rooms/{o['room_id']}/messages", json={"body": "persist"}, headers=auth(o["token"]))
    async with make_client(db) as c2:
        p = await c2.get(f"/v1/rooms/{o['room_id']}/messages", params={"timeout": 1}, headers=auth(j["token"]))
        assert p.json()["messages"][0]["body"] == "persist"


async def test_logs_exclude_bodies(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    async with make_client(str(tmp_path / "a.db")) as c:
        o, j = await setup_room(c)
        await c.post(f"/v1/rooms/{o['room_id']}/messages", json={"body": "SECRET-BODY-123"},
                     headers=auth(o["token"]))
    assert "SECRET-BODY-123" not in caplog.text
