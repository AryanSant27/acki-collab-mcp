import json

import httpx

from collab_gateway.client import HubClient
from collab_gateway.server import GatewayState, GatewayTools
from test_tools import SpyTransport, make_app


def make(app, tmp_path, name, label):
    tools = GatewayTools(HubClient("http://hub", transport=SpyTransport(app)),
                         GatewayState(str(tmp_path / f"{name}.json")), label,
                         sessions_dir=str(tmp_path / f"{name}-sessions"))
    return tools


def msg_events(tmp_path, name, rid):
    path = tmp_path / f"{name}-sessions" / rid / "events.ndjson"
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()
            if json.loads(l)["type"] == "message.posted"]


async def exchange(tmp_path):
    app = make_app(tmp_path)
    a, b = make(app, tmp_path, "a", "alice"), make(app, tmp_path, "b", "bob")
    o = await a.open_room("cache?", "brief")
    await b.join_room(o["invite"])
    await a.send_message("héllo 🎉\r\none", kind="proposal", claims=["c"])
    await b.wait_for_reply(timeout=1)
    await b.send_message("two", kind="agree")
    await a.wait_for_reply(timeout=1)
    await a.conclude("agreed", "go with it", "basis")
    await b.wait_for_reply(timeout=1)
    return app, a, b, o["room_id"]


async def test_both_machines_hold_identical_message_events(tmp_path):
    app, a, b, rid = await exchange(tmp_path)
    ea, eb = msg_events(tmp_path, "a", rid), msg_events(tmp_path, "b", rid)
    pick = lambda evs: [(e["id"], e["payload"]["message"]["body"], e["payload"]["message"]["seq"]) for e in evs]
    assert pick(ea) == pick(eb) and len(ea) == 2
    assert pick(ea)[0][1] == "héllo 🎉\r\none"
    assert {e["payload"]["message"]["author_label"] for e in ea} == {"alice", "bob"}


async def test_repoll_from_zero_adds_no_duplicates(tmp_path):
    app, a, b, rid = await exchange(tmp_path)
    await b.wait_for_reply(since=0, timeout=1)
    b2 = make(app, tmp_path, "b", "bob")  # restarted gateway, same dirs
    await b2.wait_for_reply(since=0, timeout=1)
    assert len(msg_events(tmp_path, "b", rid)) == 2
    transcript = (tmp_path / "b-sessions" / rid / "transcript.md").read_text(encoding="utf-8")
    assert transcript.count("héllo") == 1


async def test_resolution_saved_and_served_locally_after_hub_loss(tmp_path):
    app, a, b, rid = await exchange(tmp_path)
    assert (tmp_path / "a-sessions" / rid / "resolution.json").exists()
    fresh = make_app(tmp_path, "fresh")  # hub forgot everything (restart or purge)
    a2 = GatewayTools(HubClient("http://hub", transport=httpx.ASGITransport(app=fresh)),
                      GatewayState(str(tmp_path / "a.json")), "alice",
                      sessions_dir=str(tmp_path / "a-sessions"))
    res = await a2.get_resolution()
    assert res["text"] == "go with it" and "error" not in res


async def test_room_lost_without_local_resolution_keeps_record(tmp_path):
    app = make_app(tmp_path)
    a, b = make(app, tmp_path, "a", "alice"), make(app, tmp_path, "b", "bob")
    o = await a.open_room("t", "b")
    await b.join_room(o["invite"])
    await a.send_message("kept message")
    fresh = make_app(tmp_path, "fresh")
    a2 = GatewayTools(HubClient("http://hub", transport=httpx.ASGITransport(app=fresh)),
                      GatewayState(str(tmp_path / "a.json")), "alice",
                      sessions_dir=str(tmp_path / "a-sessions"))
    assert (await a2.get_resolution())["error"] == "room_lost"
    assert (await a2.wait_for_reply(timeout=0.05))["error"] == "room_lost"
    rid = o["room_id"]
    transcript = (tmp_path / "a-sessions" / rid / "transcript.md").read_text(encoding="utf-8")
    assert "kept message" in transcript and "room lost" in transcript.lower()


async def test_undecryptable_peer_message_recorded_as_placeholder(tmp_path):
    from collab_gateway.crypto import make_invite, new_key, split_invite
    app = make_app(tmp_path)
    a, b = make(app, tmp_path, "a", "alice"), make(app, tmp_path, "b", "bob")
    o = await a.open_room("t", "b")
    code, _ = split_invite(o["invite"])
    await b.join_room(make_invite(code, new_key()))  # wrong key
    await a.send_message("secret")
    got = await b.wait_for_reply(timeout=1)
    assert got["messages"][0]["error"] == "undecryptable"
    ev = msg_events(tmp_path, "b", o["room_id"])
    assert ev[0]["payload"]["message"]["body"] == "[undecryptable]"


class BodySpy(SpyTransport):
    bodies: list = []

    async def handle_async_request(self, request):
        self.bodies.append(request.content)
        return await super().handle_async_request(request)


async def test_own_open_and_join_record_workspace_and_hub_never_sees_it(tmp_path):
    spy = BodySpy(make_app(tmp_path))
    spy.bodies = []
    a, b = (GatewayTools(HubClient("http://hub", transport=spy), GatewayState(str(tmp_path / f"{n}.json")),
                         label, sessions_dir=str(tmp_path / f"{n}-sessions"), workspace=f"/work/{label}-dir")
            for n, label in (("a", "alice"), ("b", "bob")))
    o = await a.open_room("cache?", "brief")
    await b.join_room(o["invite"])
    await b.send_message("hi", kind="statement")
    await a.wait_for_reply(timeout=1)

    def events(name):
        path = tmp_path / f"{name}-sessions" / o["room_id"] / "events.ndjson"
        return {e["type"]: e["payload"] for e in map(json.loads, path.read_text(encoding="utf-8").splitlines())}

    assert events("a")["room.opened"]["workspace"] == "/work/alice-dir"
    assert "workspace" not in events("a")["room.joined"]  # that event is about the peer
    assert events("b")["room.joined"]["workspace"] == "/work/bob-dir"
    assert spy.bodies and not any(b"-dir" in body for body in spy.bodies)
