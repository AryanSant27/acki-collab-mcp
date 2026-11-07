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


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_hub(port: int, db: str) -> subprocess.Popen:
    env = {**os.environ, "COLLAB_PORT": str(port), "COLLAB_DB_PATH": db, "COLLAB_STORE": "sqlite"}
    proc = subprocess.Popen([sys.executable, "-m", "collab_hub"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5).status_code == 200:
                return proc
        except httpx.TransportError:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError("hub did not start")


async def call(session: ClientSession, name: str, **args):
    res = await session.call_tool(name, args)
    return json.loads(res.content[0].text)


async def test_full_exchange_with_real_processes(tmp_path):
    port, db = free_port(), str(tmp_path / "e2e.db")
    hub = start_hub(port, db)
    try:
        async with AsyncExitStack() as stack:
            sessions = {}
            for label in ("alice", "bob"):
                params = StdioServerParameters(
                    command=sys.executable, args=["-m", "collab_gateway"],
                    env={**os.environ, "COLLAB_HUB_URL": f"http://127.0.0.1:{port}",
                         "COLLAB_LABEL": label, "COLLAB_STATE_FILE": str(tmp_path / f"{label}.json")})
                read, write = await stack.enter_async_context(stdio_client(params))
                s = await stack.enter_async_context(ClientSession(read, write))
                await s.initialize()
                sessions[label] = s
            a, b = sessions["alice"], sessions["bob"]

            opened = await call(a, "open_room", topic="cache", brief="local or redis?")
            await call(b, "join_room", invite=opened["invite"])

            bodies = [f"round {i}: héllo 🎉 é\r\nline two" for i in range(1, 4)]
            for i, body in enumerate(bodies):
                sender, receiver = (a, b) if i % 2 == 0 else (b, a)
                await call(sender, "send_message", body=body, kind="challenge")
                got = await call(receiver, "wait_for_reply", timeout=5)
                assert got["status"] == "messages" and got["messages"][0]["body"] == body

            await call(b, "send_message", body="fine by me", kind="agree")
            await call(a, "wait_for_reply", timeout=5)
            res = await call(a, "conclude", outcome="agreed", resolution="use redis", basis="shared replicas")
            assert res["outcome"] == "agreed"
            closed = await call(b, "wait_for_reply", timeout=5)
            assert closed["status"] == "closed"

        hub.terminate()
        hub.wait(10)
        hub = start_hub(port, db)  # restart on the same database
        again = httpx.get(f"http://127.0.0.1:{port}/v1/rooms/{opened['room_id']}/resolution",
                          headers={"Authorization": "Bearer " + json.loads(
                              (tmp_path / "alice.json").read_text())["token"]})
        assert again.json()["text"].startswith("v1.") and "use redis" not in again.text  # hub holds ciphertext only
    finally:
        hub.terminate()
