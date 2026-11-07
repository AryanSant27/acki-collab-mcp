import json

import httpx
import pytest

from collab_gateway.client import HubClient
from collab_gateway.server import GatewayState, GatewayTools, build_server
from collab_hub.api import create_app
from collab_hub.config import Settings

TOOLS = {"open_room", "join_room", "send_message", "wait_for_reply", "conclude",
         "get_room", "get_resolution", "leave_room"}


class SpyTransport(httpx.AsyncBaseTransport):
    """Wraps the ASGI app: counts requests and can rewrite JSON responses."""

    def __init__(self, app, rewrite=None):
        self.inner = httpx.ASGITransport(app=app)
        self.rewrite = rewrite
        self.requests = []

    async def handle_async_request(self, request):
        self.requests.append((request.method, request.url.path))
        resp = await self.inner.handle_async_request(request)
        if self.rewrite and request.method == "GET" and request.url.path.endswith("/messages"):
            await resp.aread()
            data = self.rewrite(json.loads(resp.content))
            return httpx.Response(resp.status_code, json=data)
        return resp


def make_app(tmp_path, name="h"):
    return create_app(settings=Settings(db_path=str(tmp_path / f"{name}.db"), store="sqlite", max_body_bytes=49152))


def make_tools(app, tmp_path, name, label, rewrite=None):
    transport = SpyTransport(app, rewrite)
    tools = GatewayTools(HubClient("http://hub", transport=transport),
                         GatewayState(str(tmp_path / f"{name}.json")), label)
    tools.spy = transport
    return tools


async def paired(tmp_path, rewrite_b=None):
    app = make_app(tmp_path)
    a = make_tools(app, tmp_path, "a", "alice")
    b = make_tools(app, tmp_path, "b", "bob", rewrite_b)
    o = await a.open_room("cache?", "I think local")
    await b.join_room(o["invite"])
    return app, a, b, o


async def test_tool_list_is_exactly_eight(tmp_path):
    server = build_server(make_tools(make_app(tmp_path), tmp_path, "a", "alice"))
    assert {t.name for t in await server.list_tools()} == TOOLS


async def test_two_gateways_exchange_exact_bodies(tmp_path):
    app, a, b, o = await paired(tmp_path)
    body = "héllo 🎉\r\nsecond line"
    await a.send_message(body, kind="proposal")
    got = await b.wait_for_reply(timeout=1)
    assert got["status"] == "messages" and got["messages"][0]["body"] == body
    assert (await b.wait_for_reply(timeout=0.05))["status"] == "timeout"
    await b.send_message("reply", kind="agree")
    await a.wait_for_reply(timeout=1)
    res = await a.conclude("agreed", "go local", "both agree")
    assert res["outcome"] == "agreed" and res["text"] == "go local"
    closed = await b.wait_for_reply(timeout=1)
    assert closed["status"] == "closed" and closed["resolution"]["text"] == "go local"
    assert (await b.get_resolution())["basis"] == "both agree"


async def test_structured_fields_travel_inside_envelope(tmp_path):
    app, a, b, o = await paired(tmp_path)
    await a.send_message("text", kind="challenge", summary="s", claims=["c1"], asks=["q"],
                         evidence_refs=["f.py:1"])
    m = (await b.wait_for_reply(timeout=1))["messages"][0]
    assert (m["kind"], m["summary"], m["claims"], m["asks"], m["evidence_refs"]) == (
        "challenge", "s", ["c1"], ["q"], ["f.py:1"])
    assert m["body"] == "text"


async def test_hub_never_sees_plaintext(tmp_path):
    marker = "MARKER-7f3"
    app = make_app(tmp_path)
    a = make_tools(app, tmp_path, "a", "alice")
    b = make_tools(app, tmp_path, "b", "bob")
    o = await a.open_room(f"topic {marker}", f"brief {marker}")
    await b.join_room(o["invite"])
    await a.send_message(f"body {marker}", kind="proposal", summary=marker)
    await b.send_message(f"reply {marker}", kind="agree")
    await a.conclude("agreed", f"resolution {marker}", f"basis {marker}")
    db = app.state.service.store._db
    dump = " ".join(str(tuple(r)) for t in ("rooms", "messages", "participants", "invites")
                    for r in db.execute(f"SELECT * FROM {t}"))
    assert "v1." in dump and marker not in dump


@pytest.mark.parametrize("bad", ["abc", "abc.", ".key", "a.b.c", "abc.!!notbase64", "abc.QUJD"])
async def test_invalid_invite_makes_no_hub_call(tmp_path, bad):
    b = make_tools(make_app(tmp_path), tmp_path, "b", "bob")
    assert (await b.join_room(bad))["error"] == "invalid_invite"
    assert b.spy.requests == []


async def test_invite_code_alone_is_not_enough(tmp_path):
    app, a, b, o = await paired(tmp_path)
    assert "." in o["invite"]  # <code>.<key>
    c = make_tools(app, tmp_path, "c", "carol")
    assert (await c.join_room(o["invite"].split(".")[0]))["error"] == "invalid_invite"


async def test_hub_flipping_kind_is_detected(tmp_path):
    def flip(data):
        for m in data.get("messages", []):
            m["kind"] = "agree"
        return data
    app, a, b, o = await paired(tmp_path, rewrite_b=flip)
    await a.send_message("real statement", kind="statement")
    m = (await b.wait_for_reply(timeout=1))["messages"][0]
    assert m["error"] == "undecryptable" and m["body"] is None


async def test_hub_rewriting_author_is_detected(tmp_path):
    def swap(data):
        for m in data.get("messages", []):
            m["author_id"] = "someone-else"
        return data
    app, a, b, o = await paired(tmp_path, rewrite_b=swap)
    await a.send_message("hello", kind="statement")
    assert (await b.wait_for_reply(timeout=1))["messages"][0]["error"] == "undecryptable"


async def test_wrong_key_joiner_gets_undecryptable_not_exception(tmp_path):
    from collab_gateway.crypto import make_invite, new_key, split_invite
    app = make_app(tmp_path)
    a = make_tools(app, tmp_path, "a", "alice")
    b = make_tools(app, tmp_path, "b", "bob")
    o = await a.open_room("t", "b")
    code, _ = split_invite(o["invite"])
    out = await b.join_room(make_invite(code, new_key()))
    assert out["error"] == "undecryptable"
    await a.send_message("secret", kind="statement")
    m = (await b.wait_for_reply(timeout=1))["messages"][0]
    assert m["error"] == "undecryptable" and m["body"] is None


async def test_oversize_ciphertext_refused_before_send(tmp_path):
    app, a, b, o = await paired(tmp_path)
    before = len(a.spy.requests)
    assert (await a.send_message("x" * 40000))["error"] == "too_large"
    assert len(a.spy.requests) == before
    assert "id" in await a.send_message("y" * 30000)  # wire ~40 KB fits


async def test_room_lost_after_hub_replaced(tmp_path):
    app, a, b, o = await paired(tmp_path)
    fresh = make_app(tmp_path, "fresh")
    a2 = GatewayTools(HubClient("http://hub", transport=httpx.ASGITransport(app=fresh)),
                      GatewayState(str(tmp_path / "a.json")), "alice")
    assert (await a2.wait_for_reply(timeout=0.05))["error"] == "room_lost"


async def test_hub_unreachable_is_tool_error(tmp_path):
    def boom(request):
        raise httpx.ConnectError("down")
    tools = GatewayTools(HubClient("http://hub", transport=httpx.MockTransport(boom)),
                         GatewayState(str(tmp_path / "s.json")), "alice")
    assert (await tools.open_room("t", "b"))["error"] == "hub_unreachable"


async def test_state_survives_restart(tmp_path):
    app, a, b, o = await paired(tmp_path)
    await a.send_message("one")
    await b.wait_for_reply(timeout=1)
    await a.send_message("two")
    b2 = make_tools(app, tmp_path, "b", "bob")  # new process, same state file
    got = await b2.wait_for_reply(timeout=1)
    assert [m["body"] for m in got["messages"]] == ["two"]


async def test_no_room_error(tmp_path):
    a = make_tools(make_app(tmp_path), tmp_path, "a", "alice")
    assert (await a.wait_for_reply(timeout=0.05))["error"] == "no_room"
