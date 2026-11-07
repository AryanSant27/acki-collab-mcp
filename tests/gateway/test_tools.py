import httpx

from collab_gateway.client import HubClient
from collab_gateway.server import GatewayState, GatewayTools, build_server
from collab_hub.api import create_app
from collab_hub.config import Settings

TOOLS = {"open_room", "join_room", "send_message", "wait_for_reply", "conclude",
         "get_room", "get_resolution", "leave_room"}


def make_tools(app, tmp_path, name, label):
    client = HubClient("http://hub", transport=httpx.ASGITransport(app=app))
    return GatewayTools(client, GatewayState(str(tmp_path / f"{name}.json")), label)


async def test_tool_list_is_exactly_eight(tmp_path):
    app = create_app(settings=Settings(db_path=str(tmp_path / "h.db")))
    server = build_server(make_tools(app, tmp_path, "a", "alice"))
    assert {t.name for t in await server.list_tools()} == TOOLS


async def test_two_gateways_exchange_exact_bodies(tmp_path):
    app = create_app(settings=Settings(db_path=str(tmp_path / "h.db")))
    a = make_tools(app, tmp_path, "a", "alice")
    b = make_tools(app, tmp_path, "b", "bob")
    opened = await a.open_room("cache?", "I think local")
    await b.join_room(opened["invite"])
    body = "héllo 🎉\r\nsecond line"
    await a.send_message(body, kind="proposal")
    got = await b.wait_for_reply(timeout=1)
    assert got["status"] == "messages" and got["messages"][0]["body"] == body
    again = await b.wait_for_reply(timeout=0.05)
    assert again["status"] == "timeout"  # cursor advanced, no redelivery
    await b.send_message("reply", kind="agree")
    await a.wait_for_reply(timeout=1)
    res = await a.conclude("agreed", "go local", "both agree")
    assert res["outcome"] == "agreed"
    closed = await b.wait_for_reply(timeout=1)
    assert closed["status"] == "closed" and closed["resolution"]["text"] == "go local"
    assert (await b.get_resolution())["text"] == "go local"


async def test_structured_args_become_acki_block(tmp_path):
    app = create_app(settings=Settings(db_path=str(tmp_path / "h.db")))
    a = make_tools(app, tmp_path, "a", "alice")
    b = make_tools(app, tmp_path, "b", "bob")
    o = await a.open_room("t", "b")
    await b.join_room(o["invite"])
    await a.send_message("text", kind="challenge", summary="s", claims=["c1"])
    got = await b.wait_for_reply(timeout=1)
    m = got["messages"][0]
    assert m["kind"] == "challenge" and m["parsed"]["claims"] == ["c1"]


async def test_hub_unreachable_is_tool_error(tmp_path):
    def boom(request):
        raise httpx.ConnectError("down")
    client = HubClient("http://hub", transport=httpx.MockTransport(boom))
    tools = GatewayTools(client, GatewayState(str(tmp_path / "s.json")), "alice")
    assert (await tools.open_room("t", "b"))["error"] == "hub_unreachable"


async def test_state_survives_restart(tmp_path):
    app = create_app(settings=Settings(db_path=str(tmp_path / "h.db")))
    a = make_tools(app, tmp_path, "a", "alice")
    b = make_tools(app, tmp_path, "b", "bob")
    o = await a.open_room("t", "b")
    await b.join_room(o["invite"])
    await a.send_message("one")
    await b.wait_for_reply(timeout=1)
    await a.send_message("two")
    b2 = make_tools(app, tmp_path, "b", "bob")  # new process, same state file
    got = await b2.wait_for_reply(timeout=1)
    assert [m["body"] for m in got["messages"]] == ["two"]


async def test_no_room_error(tmp_path):
    app = create_app(settings=Settings(db_path=str(tmp_path / "h.db")))
    a = make_tools(app, tmp_path, "a", "alice")
    assert (await a.wait_for_reply(timeout=0.05))["error"] == "no_room"
