import json
import os
import uuid
from functools import wraps
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from .client import HubClient, HubHTTPError, HubUnreachable


class GatewayState:
    """Persists {room_id, token, label, cursor} so a restarted gateway (or the parent
    session sharing the same state file) can continue."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.data: dict = {}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, **kw) -> None:
        self.data.update(kw)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data), encoding="utf-8")


def _guard(fn):
    @wraps(fn)
    async def wrapper(self, *a, **kw):
        try:
            return await fn(self, *a, **kw)
        except HubUnreachable:
            return {"error": "hub_unreachable"}
        except HubHTTPError as e:
            return {"error": e.code, "status": e.status}
    return wrapper


class GatewayTools:
    def __init__(self, client: HubClient, state: GatewayState, label: str):
        self.client, self.state, self.label = client, state, label

    def _room(self):
        d = self.state.data
        return (d.get("room_id"), d.get("token")) if d.get("room_id") else (None, None)

    @_guard
    async def open_room(self, topic: str, brief: str = "") -> dict:
        r = await self.client.open_room(topic, brief, self.label)
        self.state.save(room_id=r["room_id"], token=r["token"], label=self.label, cursor=0)
        return {"room_id": r["room_id"], "invite": r["invite"]}

    @_guard
    async def join_room(self, invite: str) -> dict:
        r = await self.client.join_room(invite, self.label)
        self.state.save(room_id=r["room_id"], token=r["token"], label=self.label, cursor=0)
        return {"room_id": r["room_id"], "topic": r["topic"], "brief": r["brief"]}

    @_guard
    async def send_message(self, body: str, kind: str = "statement", summary: str | None = None,
                           claims: list[str] | None = None, asks: list[str] | None = None,
                           evidence_refs: list[str] | None = None) -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        block = {k: v for k, v in {"summary": summary, "claims": claims, "asks": asks,
                                   "evidence_refs": evidence_refs}.items() if v}
        if block:  # kind travels as an API field; the block only carries structured extras
            body = body + "\n\n```acki\n" + json.dumps(block) + "\n```"
        key = uuid.uuid4().hex
        try:
            m = await self.client.send(room_id, token, body, kind, key)
        except HubUnreachable:
            m = await self.client.send(room_id, token, body, kind, key)  # retry, same key
        return {"id": m["id"], "seq": m["seq"], "kind": m["kind"]}

    @_guard
    async def wait_for_reply(self, since: int | None = None, timeout: float | None = None) -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        cursor = self.state.data.get("cursor", 0) if since is None else since
        r = await self.client.poll(room_id, token, cursor, timeout)
        if r["next_since"] != cursor:
            self.state.save(cursor=r["next_since"])
        out = {"status": r["status"], "messages": r["messages"]}
        if r["status"] == "closed":
            out["resolution"] = r["resolution"]
        return out

    @_guard
    async def conclude(self, outcome: str, resolution: str, basis: str = "") -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        return await self.client.conclude(room_id, token, outcome, resolution, basis)

    @_guard
    async def get_room(self) -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        return await self.client.room(room_id, token)

    @_guard
    async def get_resolution(self, room_id: str | None = None) -> dict:
        cur, token = self._room()
        if not cur or (room_id and room_id != cur):
            return {"error": "unknown_room"}
        return await self.client.resolution(cur, token)

    @_guard
    async def leave_room(self) -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        return await self.client.leave(room_id, token)


def build_server(tools: GatewayTools) -> FastMCP:
    server = FastMCP("collab-gateway")
    for name in ("open_room", "join_room", "send_message", "wait_for_reply", "conclude",
                 "get_room", "get_resolution", "leave_room"):
        server.add_tool(getattr(tools, name), name=name)
    return server


def default_state_path() -> str:
    return os.environ.get("COLLAB_STATE_FILE") or str(Path.home() / ".collab" / "state.json")
