import json
import os
import uuid
from functools import wraps
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from .client import HubClient, HubHTTPError, HubUnreachable
from .recorder import SessionRecorder
from .crypto import (InvalidInvite, Undecryptable, make_invite, new_key, open_wire, seal,
                     split_invite)

MAX_WIRE_BYTES = 49152
PLAIN_FIELDS = ("text", "basis")


class GatewayState:
    """Persists {room_id, token, label, cursor, key, participant_id} so a restarted gateway
    (or the parent session sharing the same state file) can continue."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.data: dict = {}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, **kw) -> None:
        self.data.update(kw)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data), encoding="utf-8")


def _guard(room_scoped: bool = False):
    def deco(fn):
        @wraps(fn)
        async def wrapper(self, *a, **kw):
            try:
                return await fn(self, *a, **kw)
            except HubUnreachable:
                return {"error": "hub_unreachable"}
            except InvalidInvite:
                return {"error": "invalid_invite"}
            except HubHTTPError as e:
                if room_scoped and e.status == 404:
                    self._note_lost()
                    return {"error": "room_lost"}
                return {"error": e.code, "status": e.status}
        return wrapper
    return deco


class GatewayTools:
    def __init__(self, client: HubClient, state: GatewayState, label: str,
                 sessions_dir: str | None = None, workspace: str | None = None):
        self.client, self.state, self.label = client, state, label
        self.sessions_dir = sessions_dir  # None disables local recording
        self.workspace = workspace  # recorded locally only, never sent to the hub

    # ---- local record
    def _rec(self, room_id: str | None = None) -> SessionRecorder | None:
        room_id = room_id or self.state.data.get("room_id")
        return SessionRecorder(self.sessions_dir, room_id) if self.sessions_dir and room_id else None

    def _note_lost(self) -> None:
        rec = self._rec()
        if rec:
            rec.record_lost()

    async def _label_for(self, author_id: str) -> str:
        if author_id == self.state.data.get("participant_id"):
            return self.label
        labels = self.state.data.get("labels", {})
        if author_id not in labels:
            room_id, token = self._room()
            view = await self.client.room(room_id, token)
            labels = {**labels, **view.get("participant_map", {})}
            self.state.save(labels=labels)
        return labels.get(author_id, "peer")

    def _record_closed(self, resolution: dict | None) -> None:
        rec = self._rec()
        if rec and resolution is not None:
            rec.record_closed(resolution)

    # ---- helpers
    def _room(self):
        d = self.state.data
        return (d.get("room_id"), d.get("token")) if d.get("room_id") else (None, None)

    def _key(self) -> bytes:
        from .crypto import _b64d
        return _b64d(self.state.data["key"])

    def _try_open(self, wire, aad: str):
        """Decrypt a hub-held field. Values without the v1. prefix are hub-authored plaintext
        (for example 'round limit reached') and pass through unchanged."""
        if wire is None or not isinstance(wire, str) or not wire.startswith("v1."):
            return wire, False
        try:
            return open_wire(self._key(), wire, aad), False
        except Undecryptable:
            return None, True

    def _decrypt_resolution(self, res: dict | None) -> dict | None:
        if res is None:
            return None
        out, room_id = dict(res), self.state.data.get("room_id")
        for f in PLAIN_FIELDS:
            val, bad = self._try_open(res.get(f), f"{room_id}|resolution")
            out[f] = val
            if bad:
                out["error"] = "undecryptable"
        return out

    def _decrypt_message(self, m: dict) -> dict:
        room_id = self.state.data["room_id"]
        base = {"id": m["id"], "seq": m["seq"], "kind": m["kind"], "author_id": m["author_id"],
                "created_at": m.get("created_at")}
        try:
            env = json.loads(open_wire(self._key(), m["body"], f"{room_id}|{m['author_id']}|{m['kind']}"))
        except (Undecryptable, ValueError):
            return {**base, "body": None, "error": "undecryptable"}
        return {**base, "body": env.get("body"), "summary": env.get("summary"),
                "claims": env.get("claims") or [], "asks": env.get("asks") or [],
                "evidence_refs": env.get("evidence_refs") or []}

    def _save_room(self, r: dict, key: bytes) -> None:
        self.state.save(room_id=r["room_id"], token=r["token"], label=self.label, cursor=0,
                        key=make_invite("", key)[1:], participant_id=r["participant_id"])

    # ---- tools
    @_guard()
    async def open_room(self, topic: str, brief: str = "") -> dict:
        key = new_key()
        r = await self.client.open_room(seal(key, topic, "topic"), seal(key, brief, "brief"), self.label)
        self._save_room(r, key)
        rec = self._rec(r["room_id"])
        if rec:
            rec.record_opened(topic, brief, self.label, self.workspace)
        return {"room_id": r["room_id"], "invite": make_invite(r["invite"], key)}

    @_guard()
    async def join_room(self, invite: str) -> dict:
        code, key = split_invite(invite)  # raises InvalidInvite before any hub call
        r = await self.client.join_room(code, self.label)
        self._save_room(r, key)
        topic, bad1 = self._try_open(r["topic"], "topic")
        brief, bad2 = self._try_open(r["brief"], "brief")
        out = {"room_id": r["room_id"], "topic": topic, "brief": brief}
        rec = self._rec(r["room_id"])
        if rec:
            rec.record_opened(topic or "[undecryptable]", brief or "", None, self.workspace)
            rec.record_joined(self.label, self.workspace)
        if bad1 or bad2:
            out["error"] = "undecryptable"
        return out

    @_guard(room_scoped=True)
    async def send_message(self, body: str, kind: str = "statement", summary: str | None = None,
                           claims: list[str] | None = None, asks: list[str] | None = None,
                           evidence_refs: list[str] | None = None) -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        envelope = json.dumps({"body": body, "summary": summary, "claims": claims or [],
                               "asks": asks or [], "evidence_refs": evidence_refs or []},
                              ensure_ascii=False)
        wire = seal(self._key(), envelope, f"{room_id}|{self.state.data['participant_id']}|{kind}")
        if len(wire.encode("utf-8")) > MAX_WIRE_BYTES:
            return {"error": "too_large"}
        idem = uuid.uuid4().hex
        try:
            m = await self.client.send(room_id, token, wire, kind, idem)
        except HubUnreachable:
            m = await self.client.send(room_id, token, wire, kind, idem)  # retry, same key
        rec = self._rec()
        if rec:
            rec.record_message(m["seq"], self.label, kind, body, summary, claims or [], asks or [],
                               evidence_refs or [], m["created_at"])
        return {"id": m["id"], "seq": m["seq"], "kind": m["kind"]}

    @_guard(room_scoped=True)
    async def wait_for_reply(self, since: int | None = None, timeout: float | None = None) -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        cursor = self.state.data.get("cursor", 0) if since is None else since
        r = await self.client.poll(room_id, token, cursor, timeout)
        if r["next_since"] != cursor:
            self.state.save(cursor=r["next_since"])
        msgs = [self._decrypt_message(m) for m in r["messages"]]
        out = {"status": r["status"], "messages": msgs}
        rec = self._rec()
        if rec:
            for m in msgs:
                label = await self._label_for(m["author_id"])
                rec.record_joined(label)
                rec.record_message(m["seq"], label, m["kind"],
                                   m["body"] if m["body"] is not None else "[undecryptable]",
                                   m.get("summary"), m.get("claims", []), m.get("asks", []),
                                   m.get("evidence_refs", []), m.get("created_at") or "")
        if r["status"] == "closed":
            out["resolution"] = self._decrypt_resolution(r["resolution"])
            self._record_closed(out["resolution"])
        return out

    @_guard(room_scoped=True)
    async def conclude(self, outcome: str, resolution: str, basis: str = "") -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        key, aad = self._key(), f"{room_id}|resolution"
        res = await self.client.conclude(room_id, token, outcome, seal(key, resolution, aad),
                                         seal(key, basis, aad))
        out = self._decrypt_resolution(res)
        self._record_closed(out)
        return out

    @_guard(room_scoped=True)
    async def get_room(self) -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        view = await self.client.room(room_id, token)
        view["topic"], _ = self._try_open(view["topic"], "topic")
        view["brief"], _ = self._try_open(view["brief"], "brief")
        view["resolution"] = self._decrypt_resolution(view.get("resolution"))
        return view

    @_guard(room_scoped=True)
    async def get_resolution(self, room_id: str | None = None) -> dict:
        cur, token = self._room()
        if not cur or (room_id and room_id != cur):
            return {"error": "unknown_room"}
        rec = self._rec()
        if rec and (local := rec.read_resolution()) is not None:
            return local
        out = self._decrypt_resolution(await self.client.resolution(cur, token))
        self._record_closed(out)
        return out

    @_guard(room_scoped=True)
    async def leave_room(self) -> dict:
        room_id, token = self._room()
        if not room_id:
            return {"error": "no_room"}
        out = self._decrypt_resolution(await self.client.leave(room_id, token))
        self._record_closed(out)
        return out


def build_server(tools: GatewayTools) -> FastMCP:
    server = FastMCP("collab-gateway")
    for name in ("open_room", "join_room", "send_message", "wait_for_reply", "conclude",
                 "get_room", "get_resolution", "leave_room"):
        server.add_tool(getattr(tools, name), name=name)
    return server


def default_state_path() -> str:
    return os.environ.get("COLLAB_STATE_FILE") or str(Path.home() / ".collab" / "state.json")
