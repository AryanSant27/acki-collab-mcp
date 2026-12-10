import asyncio
import hashlib
from collections import deque
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Literal

from pydantic import BaseModel

from .config import Settings
from .models import (Kind, Message, Outcome, Participant, Resolution, Room,
                     RoomState)
from .store import RoomStore

CLOSING_EXEMPT = {Kind.agree, Kind.conclude}


class HubError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class OpenedRoom(BaseModel):
    room_id: str
    invite: str
    token: str
    participant_id: str


class JoinedRoom(BaseModel):
    room_id: str
    token: str
    topic: str
    brief: str
    participant_id: str


class RoomView(BaseModel):
    id: str
    topic: str
    brief: str
    state: RoomState
    rounds: int
    participants: list[str]
    resolution: Resolution | None = None
    participant_map: dict[str, str] = {}


class WaitResult(BaseModel):
    status: Literal["messages", "timeout", "closed"]
    messages: list[Message] = []
    resolution: Resolution | None = None
    next_since: int = 0


class RoomService:
    def __init__(self, store: RoomStore, settings: Settings, clock: Callable[[], datetime] = _utcnow):
        self.store = store
        self.settings = settings
        self.clock = clock
        self._conds: dict[str, asyncio.Condition] = {}
        self._sent: dict[str, deque] = {}
        self.last_purged = 0
        self._room_keys: dict[str, set[str]] = {}  # room id -> keys that opened or joined it
        self._invite_rooms: dict[str, str] = {}  # invite hash -> room id

    # ---- helpers
    def _cond(self, room_id: str) -> asyncio.Condition:
        return self._conds.setdefault(room_id, asyncio.Condition())

    async def _notify(self, room_id: str) -> None:
        cond = self._cond(room_id)
        async with cond:
            cond.notify_all()

    def _peer(self, p: Participant) -> Participant | None:
        return next((x for x in self.store.list_participants(p.room_id) if x.id != p.id), None)

    def _touch(self, p: Participant) -> None:
        now = self.clock()
        self.store.touch_participant(p.id, now)

    def _bump(self, room: Room) -> None:
        room.last_activity = self.clock()
        self.store.update_room(room)

    def rounds(self, room_id: str) -> int:
        counts = self.store.count_messages_by_author(room_id)
        parts = self.store.list_participants(room_id)
        if len(parts) < 2:
            return 0
        return min(counts.get(p.id, 0) for p in parts)

    async def _close(self, room_id: str, res: Resolution) -> Resolution:
        now = self.clock()
        if not self.store.close_room(room_id, res, now):
            raise HubError(409, "room_closed")
        stored = self.store.get_room(room_id).resolution
        await self._notify(room_id)
        return stored

    def _live_room(self, p: Participant) -> Room:
        room = self.store.get_room(p.room_id)
        if room is None:
            raise HubError(404, "not_found")
        if room.state == RoomState.closed:
            raise HubError(409, "room_closed")
        return room

    def _new_participant(self, room_id: str, label: str) -> tuple[Participant, str]:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        p = Participant(id=uuid.uuid4().hex, room_id=room_id, label=label,
                        token_hash=_hash(token), joined_at=now, last_seen=now)
        self.store.add_participant(p)
        return p, token

    # ---- rooms
    def _live_rooms_for_key(self, key_id: str) -> int:
        live = 0
        for rid, keys in list(self._room_keys.items()):
            room = self.store.get_room(rid)
            if room is None:
                del self._room_keys[rid]
                self._invite_rooms = {h: r for h, r in self._invite_rooms.items() if r != rid}
            elif key_id in keys and room.state != RoomState.closed:
                live += 1
        return live

    async def open_room(self, topic: str, brief: str, label: str,
                        api_key_id: str | None = None) -> OpenedRoom:
        if self.store.count_live_rooms() >= self.settings.max_rooms:
            raise HubError(503, "hub_full")
        if api_key_id is not None and self._live_rooms_for_key(api_key_id) >= self.settings.rooms_per_key:
            raise HubError(429, "quota_exceeded")
        now = self.clock()
        room = Room(id=uuid.uuid4().hex, topic=topic, brief=brief, created_at=now, last_activity=now)
        self.store.create_room(room)
        if api_key_id is not None:
            self._room_keys[room.id] = {api_key_id}
        p, token = self._new_participant(room.id, label)
        invite = secrets.token_urlsafe(16)
        if api_key_id is not None:
            self._invite_rooms[_hash(invite)] = room.id
        self.store.put_invite(_hash(invite), room.id,
                              now + timedelta(seconds=self.settings.invite_ttl_s))
        return OpenedRoom(room_id=room.id, invite=invite, token=token, participant_id=p.id)

    async def join_room(self, invite: str, label: str,
                        api_key_id: str | None = None) -> JoinedRoom:
        if api_key_id is not None:
            # checked before the invite is consumed, so a refused join does not burn it
            target = self._invite_rooms.get(_hash(invite))
            already_counted = api_key_id in self._room_keys.get(target, ())
            if not already_counted and self._live_rooms_for_key(api_key_id) >= self.settings.rooms_per_key:
                raise HubError(429, "quota_exceeded")
        room_id = self.store.consume_invite(_hash(invite), self.clock())
        if room_id is None:
            raise HubError(404, "not_found")
        room = self.store.get_room(room_id)
        if room.state == RoomState.closed:
            raise HubError(409, "room_closed")
        if room.state != RoomState.open or len(self.store.list_participants(room_id)) >= 2:
            raise HubError(404, "not_found")
        p, token = self._new_participant(room_id, label)
        if api_key_id is not None:
            self._room_keys.setdefault(room_id, set()).add(api_key_id)
        room.state = RoomState.active
        self._bump(room)
        await self._notify(room_id)
        return JoinedRoom(room_id=room_id, token=token, topic=room.topic, brief=room.brief,
                          participant_id=p.id)

    def authenticate(self, token: str, room_id: str) -> Participant:
        p = self.store.get_participant_by_token_hash(_hash(token))
        if p is None or p.room_id != room_id:
            raise HubError(404, "not_found")
        return p

    def get_room(self, p: Participant) -> RoomView:
        room = self.store.get_room(p.room_id)
        return RoomView(id=room.id, topic=room.topic, brief=room.brief, state=room.state,
                        rounds=self.rounds(room.id), resolution=room.resolution,
                        participants=[x.label for x in self.store.list_participants(room.id)],
                        participant_map={x.id: x.label for x in self.store.list_participants(room.id)})

    # ---- messages
    async def send_message(self, p: Participant, body: str, kind: Kind, *,
                           client_msg_id: str | None = None) -> Message:
        room = self._live_room(p)
        if room.state != RoomState.active:
            raise HubError(409, "not_active")
        if len(body.encode("utf-8")) > self.settings.max_body_bytes:
            raise HubError(413, "too_large")
        if (self.store.room_message_bytes(room.id) + len(body.encode("utf-8"))
                > self.settings.max_room_bytes):
            raise HubError(413, "room_full")
        self._rate_check(p, client_msg_id)
        msg = Message(id=uuid.uuid4().hex, room_id=room.id, author_id=p.id, kind=kind, body=body,
                      created_at=self.clock())
        stored = self.store.append_message(msg, client_msg_id)
        if stored.id != msg.id:  # duplicate retry
            return stored
        self._touch(p)
        self._bump(room)
        await self._notify(room.id)
        if kind == Kind.escalate:
            await self._close(room.id, Resolution(
                outcome=Outcome.needs_human, text="escalated to human", concluded_by=p.id,
                concluded_by_label=p.label, last_peer_message_id=None))
        elif kind not in CLOSING_EXEMPT and self.rounds(room.id) >= self.settings.max_rounds:
            await self._close(room.id, Resolution(
                outcome=Outcome.needs_human, text="round limit reached"))
        return stored

    def _rate_check(self, p: Participant, client_msg_id: str | None) -> None:
        """Sliding one-minute window per participant; retries of a stored message are exempt."""
        if client_msg_id is not None and self.store.has_client_msg(p.room_id, p.id, client_msg_id):
            return
        now = self.clock()
        window = self._sent.setdefault(p.id, deque())
        while window and (now - window[0]).total_seconds() >= 60:
            window.popleft()
        if len(window) >= self.settings.rate_limit_per_min:
            raise HubError(429, "rate_limited")
        window.append(now)

    async def wait_for_reply(self, p: Participant, since: int = 0,
                             timeout: float | None = None) -> WaitResult:
        limit = self.settings.poll_timeout_s
        timeout = limit if timeout is None else min(timeout, limit)
        deadline = asyncio.get_running_loop().time() + timeout
        self._touch(p)
        cond = self._cond(p.room_id)
        while True:
            async with cond:
                room = self.store.get_room(p.room_id)
                if room is None:
                    raise HubError(404, "not_found")
                new = self.store.messages_after(p.room_id, since)
                peer_msgs = [m for m in new if m.author_id != p.id]
                next_since = max((m.seq for m in new), default=since)
                if room.state == RoomState.closed:
                    return WaitResult(status="closed", messages=peer_msgs,
                                      resolution=room.resolution, next_since=next_since)
                if peer_msgs:
                    return WaitResult(status="messages", messages=peer_msgs, next_since=next_since)
                since = next_since if new else since
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    return WaitResult(status="timeout", next_since=since)
                try:
                    await asyncio.wait_for(cond.wait(), remaining)
                except asyncio.TimeoutError:
                    pass

    # ---- conclusion
    async def conclude(self, p: Participant, outcome: Literal["agreed", "disagreed", "needs_human"],
                       resolution: str, basis: str) -> Resolution:
        room = self._live_room(p)
        if room.state != RoomState.active:
            raise HubError(409, "not_active")
        peer = self._peer(p)
        peer_last = self.store.last_message_by(room.id, peer.id) if peer else None
        ack = False
        if outcome == "agreed":
            ack = bool(peer_last and peer_last.kind == Kind.agree)
            final = Outcome.agreed if ack else Outcome.concluded
        elif outcome == "disagreed":
            final = Outcome.disagreed
        else:
            final = Outcome.needs_human
        return await self._close(room.id, Resolution(
            outcome=final, text=resolution, basis=basis, concluded_by=p.id,
            concluded_by_label=p.label,
            peer_acknowledged=ack, last_peer_message_id=peer_last.id if peer_last else None))

    async def leave(self, p: Participant) -> Resolution:
        room = self._live_room(p)
        return await self._close(room.id, Resolution(
            outcome=Outcome.abandoned, text="participant left", concluded_by=p.id,
            concluded_by_label=p.label))

    async def add_dissent(self, p: Participant, text: str) -> Resolution:
        room = self.store.get_room(p.room_id)
        if room is None or room.state != RoomState.closed or room.resolution is None:
            raise HubError(409, "not_closed")
        res = room.resolution
        if res.concluded_by == p.id:
            raise HubError(403, "forbidden")
        if res.dissent:
            raise HubError(409, "already_dissented")
        if self.clock() > room.closed_at + timedelta(seconds=self.settings.dissent_window_s):
            raise HubError(409, "dissent_window_closed")
        self.store.append_dissent(room.id, text)
        return self.store.get_room(room.id).resolution

    async def sweep(self, now: datetime) -> int:
        self.last_purged = 0
        for room in self.store.list_closed_rooms():
            if (now - room.closed_at).total_seconds() > self.settings.dissent_window_s:
                for part in self.store.list_participants(room.id):
                    self._sent.pop(part.id, None)
                self._conds.pop(room.id, None)
                self.store.delete_room(room.id)
                self.last_purged += 1
        closed = 0
        for room in self.store.list_unclosed_rooms():
            age = (now - room.created_at).total_seconds()
            idle = (now - room.last_activity).total_seconds()
            if age > self.settings.room_ttl_s:
                res = Resolution(outcome=Outcome.abandoned, text="room expired")
            elif idle > self.settings.idle_timeout_s:
                res = Resolution(
                    outcome=Outcome.needs_human if room.state == RoomState.active else Outcome.abandoned,
                    text="idle timeout")
            else:
                continue
            try:
                await self._close(room.id, res)
                closed += 1
            except HubError:
                pass
        return closed
