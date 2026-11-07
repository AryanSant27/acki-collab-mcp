"""End-to-end privacy tests with real hub and gateway processes."""
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import AsyncExitStack

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

MARKER = "MARKER-9c1"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_hub(port: int, workdir, log, **env) -> subprocess.Popen:
    full_env = {**os.environ, "COLLAB_PORT": str(port), "COLLAB_STORE": "memory", **env}
    full_env["PYTHONPATH"] = os.pathsep.join(sys.path)
    proc = subprocess.Popen([sys.executable, "-m", "collab_hub"], env=full_env, cwd=str(workdir),
                            stdout=open(log, "ab"), stderr=subprocess.STDOUT)
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5).status_code == 200:
                return proc
        except httpx.TransportError:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError("hub did not start")


async def open_gateway(stack, port, tmp_path, label, api_key=None):
    env = {**os.environ, "COLLAB_HUB_URL": f"http://127.0.0.1:{port}", "COLLAB_LABEL": label,
           "COLLAB_STATE_FILE": str(tmp_path / f"{label}.json"),
           "COLLAB_SESSIONS_DIR": str(tmp_path / f"{label}-sessions")}
    if api_key:
        env["COLLAB_API_KEY"] = api_key
    params = StdioServerParameters(command=sys.executable, args=["-m", "collab_gateway"], env=env)
    read, write = await stack.enter_async_context(stdio_client(params))
    session = await stack.enter_async_context(ClientSession(read, write))
    await session.initialize()
    return session


async def call(session, name, **args):
    res = await session.call_tool(name, args)
    return json.loads(res.content[0].text)


def events(tmp_path, label, rid):
    path = tmp_path / f"{label}-sessions" / rid / "events.ndjson"
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


async def test_hub_never_sees_plaintext_and_both_sides_keep_the_session(tmp_path):
    hubdir = tmp_path / "hubdir"
    hubdir.mkdir()
    log = tmp_path / "hub.log"
    port = free_port()
    hub = start_hub(port, hubdir, log, COLLAB_API_KEYS="k1")
    try:
        async with AsyncExitStack() as stack:
            a = await open_gateway(stack, port, tmp_path, "alice", "k1")
            b = await open_gateway(stack, port, tmp_path, "bob", "k1")
            o = await call(a, "open_room", topic=f"topic {MARKER}", brief=f"brief {MARKER}")
            rid = o["room_id"]
            await call(b, "join_room", invite=o["invite"])
            bodies = [f"round {i} {MARKER} héllo 🎉\r\nline two" for i in (1, 2, 3)]
            for i, body in enumerate(bodies):
                sender, receiver = (a, b) if i % 2 == 0 else (b, a)
                await call(sender, "send_message", body=body, kind="challenge")
                got = await call(receiver, "wait_for_reply", timeout=5)
                assert got["messages"][0]["body"] == body
            await call(b, "send_message", body="agreed from bob", kind="agree")
            await call(a, "wait_for_reply", timeout=5)
            res = await call(a, "conclude", outcome="agreed", resolution=f"use redis {MARKER}",
                             basis=f"replicas {MARKER}")
            assert res["outcome"] == "agreed" and res["text"] == f"use redis {MARKER}"
            assert (await call(b, "wait_for_reply", timeout=5))["status"] == "closed"

        # (a) nothing the hub logs or serves contains the marker
        token = json.loads((tmp_path / "alice.json").read_text())["token"]
        h = {"Authorization": f"Bearer {token}"}
        raw = "".join(httpx.get(f"http://127.0.0.1:{port}/v1/rooms/{rid}{suffix}", headers=h).text
                      for suffix in ("", "/messages?since=0&timeout=0.1", "/resolution"))
        assert "v1." in raw and MARKER not in raw
        assert MARKER not in log.read_text(encoding="utf-8", errors="replace")

        # (b) identical message events on both machines + resolution saved
        pick = lambda label: [(e["id"], e["payload"]["message"]["body"]) for e in events(tmp_path, label, rid)
                              if e["type"] == "message.posted"]
        assert pick("alice") == pick("bob") and len(pick("alice")) == 4
        for label in ("alice", "bob"):
            assert (tmp_path / f"{label}-sessions" / rid / "resolution.json").exists()
            assert MARKER in (tmp_path / f"{label}-sessions" / rid / "transcript.md").read_text(encoding="utf-8")

        # (d) memory mode left no database files behind
        assert list(hubdir.iterdir()) == []
    finally:
        hub.terminate()


async def test_hub_restart_loses_room_but_local_record_survives(tmp_path):
    hubdir = tmp_path / "hubdir"
    hubdir.mkdir()
    log, port = tmp_path / "hub.log", free_port()
    hub = start_hub(port, hubdir, log)
    try:
        async with AsyncExitStack() as stack:
            a = await open_gateway(stack, port, tmp_path, "alice")
            b = await open_gateway(stack, port, tmp_path, "bob")
            o = await call(a, "open_room", topic="t", brief="b")
            await call(b, "join_room", invite=o["invite"])
            await call(a, "send_message", body="kept before restart")
            hub.terminate()
            hub.wait(10)
            hub = start_hub(port, hubdir, log)  # memory store: everything is gone
            assert (await call(a, "wait_for_reply", timeout=1))["error"] == "room_lost"
            assert (await call(a, "get_resolution"))["error"] == "room_lost"
        rid = o["room_id"]
        transcript = (tmp_path / "alice-sessions" / rid / "transcript.md").read_text(encoding="utf-8")
        assert "kept before restart" in transcript and "room lost" in transcript.lower()
    finally:
        hub.terminate()


async def test_api_key_required_for_hosted_hub(tmp_path):
    hubdir = tmp_path / "hubdir"
    hubdir.mkdir()
    port = free_port()
    hub = start_hub(port, hubdir, tmp_path / "hub.log", COLLAB_API_KEYS="k1")
    try:
        async with AsyncExitStack() as stack:
            anon = await open_gateway(stack, port, tmp_path, "anon")
            assert (await call(anon, "open_room", topic="t", brief="b"))["error"] == "unauthorized"
            keyed = await open_gateway(stack, port, tmp_path, "keyed", "k1")
            assert "invite" in await call(keyed, "open_room", topic="t", brief="b")
    finally:
        hub.terminate()


def test_memory_store_internals_hold_no_plaintext():
    import asyncio

    from collab_hub.api import create_app
    from collab_hub.config import Settings
    from collab_gateway.client import HubClient
    from collab_gateway.server import GatewayState, GatewayTools
    import tempfile
    from pathlib import Path

    async def run():
        tmp = Path(tempfile.mkdtemp())
        app = create_app(settings=Settings(store="memory"))
        mk = lambda n, l: GatewayTools(HubClient("http://hub", transport=httpx.ASGITransport(app=app)),
                                       GatewayState(str(tmp / f"{n}.json")), l)
        a, b = mk("a", "alice"), mk("b", "bob")
        o = await a.open_room(f"t {MARKER}", f"b {MARKER}")
        await b.join_room(o["invite"])
        await a.send_message(f"m {MARKER}", summary=MARKER)
        await b.wait_for_reply(timeout=1)
        await a.conclude("agreed", f"r {MARKER}", f"x {MARKER}")
        return repr(vars(app.state.service.store)) + repr(vars(app.state.service))

    dump = asyncio.run(run())
    assert "v1." in dump and MARKER not in dump
