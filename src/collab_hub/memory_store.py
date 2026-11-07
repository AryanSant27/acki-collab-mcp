import threading
import uuid
from datetime import datetime

from .models import Message, Participant, Resolution, Room, RoomState


class MemoryRoomStore:
    """Process-memory store: nothing is ever written to disk. Returns copies so callers
    cannot mutate stored state except through the store's methods."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rooms: dict[str, Room] = {}
        self._participants: dict[str, Participant] = {}
        self._messages: dict[str, list[Message]] = {}
        self._client_ids: dict[tuple[str, str, str], Message] = {}
        self._invites: dict[str, dict] = {}

    # rooms
    def create_room(self, room: Room) -> None:
        with self._lock:
            self._rooms[room.id] = room.model_copy(deep=True)
            self._messages.setdefault(room.id, [])

    def get_room(self, room_id: str) -> Room | None:
        with self._lock:
            r = self._rooms.get(room_id)
            return r.model_copy(deep=True) if r else None

    def update_room(self, room: Room) -> None:
        with self._lock:
            cur = self._rooms.get(room.id)
            if cur and cur.state != RoomState.closed:
                cur.state, cur.last_activity = room.state, room.last_activity

    def list_unclosed_rooms(self) -> list[Room]:
        with self._lock:
            return [r.model_copy(deep=True) for r in self._rooms.values() if r.state != RoomState.closed]

    def list_closed_rooms(self) -> list[Room]:
        with self._lock:
            return [r.model_copy(deep=True) for r in self._rooms.values() if r.state == RoomState.closed]

    def close_room(self, room_id: str, resolution: Resolution, now: datetime) -> bool:
        with self._lock:
            cur = self._rooms.get(room_id)
            if cur is None or cur.state == RoomState.closed:
                return False
            cur.state, cur.closed_at = RoomState.closed, now
            cur.resolution = resolution.model_copy(update={"closed_at": now}, deep=True)
            return True

    def append_dissent(self, room_id: str, text: str) -> None:
        with self._lock:
            self._rooms[room_id].resolution.dissent.append(text)

    def delete_room(self, room_id: str) -> None:
        with self._lock:
            self._rooms.pop(room_id, None)
            self._messages.pop(room_id, None)
            for pid in [p.id for p in self._participants.values() if p.room_id == room_id]:
                del self._participants[pid]
            for key in [k for k in self._client_ids if k[0] == room_id]:
                del self._client_ids[key]
            for h in [h for h, i in self._invites.items() if i["room_id"] == room_id]:
                del self._invites[h]

    def count_live_rooms(self) -> int:
        with self._lock:
            return sum(1 for r in self._rooms.values() if r.state != RoomState.closed)

    # participants
    def add_participant(self, p: Participant) -> None:
        with self._lock:
            self._participants[p.id] = p.model_copy(deep=True)

    def get_participant_by_token_hash(self, h: str) -> Participant | None:
        with self._lock:
            for p in self._participants.values():
                if p.token_hash == h:
                    return p.model_copy(deep=True)
            return None

    def list_participants(self, room_id: str) -> list[Participant]:
        with self._lock:
            ps = [p for p in self._participants.values() if p.room_id == room_id]
            return [p.model_copy(deep=True) for p in sorted(ps, key=lambda x: (x.joined_at, x.id))]

    def touch_participant(self, participant_id: str, ts: datetime) -> None:
        with self._lock:
            if participant_id in self._participants:
                self._participants[participant_id].last_seen = ts

    # invites
    def put_invite(self, code_hash: str, room_id: str, expires_at: datetime) -> None:
        with self._lock:
            self._invites[code_hash] = {"room_id": room_id, "expires_at": expires_at, "used": False}

    def consume_invite(self, code_hash: str, now: datetime) -> str | None:
        with self._lock:
            inv = self._invites.get(code_hash)
            if inv is None or inv["used"] or inv["expires_at"] <= now:
                return None
            inv["used"] = True
            return inv["room_id"]

    # messages
    def append_message(self, m: Message, client_msg_id: str | None) -> Message:
        with self._lock:
            if client_msg_id is not None:
                existing = self._client_ids.get((m.room_id, m.author_id, client_msg_id))
                if existing:
                    return existing.model_copy(deep=True)
            msgs = self._messages.setdefault(m.room_id, [])
            stored = m.model_copy(update={"seq": len(msgs) + 1}, deep=True)
            msgs.append(stored)
            if client_msg_id is not None:
                self._client_ids[(m.room_id, m.author_id, client_msg_id)] = stored
            return stored.model_copy(deep=True)

    def has_client_msg(self, room_id: str, author_id: str, client_msg_id: str) -> bool:
        with self._lock:
            return (room_id, author_id, client_msg_id) in self._client_ids

    def messages_after(self, room_id: str, seq: int, limit: int = 100) -> list[Message]:
        with self._lock:
            return [m.model_copy(deep=True) for m in self._messages.get(room_id, []) if m.seq > seq][:limit]

    def count_messages_by_author(self, room_id: str) -> dict[str, int]:
        with self._lock:
            out: dict[str, int] = {}
            for m in self._messages.get(room_id, []):
                out[m.author_id] = out.get(m.author_id, 0) + 1
            return out

    def last_message_by(self, room_id: str, author_id: str) -> Message | None:
        with self._lock:
            for m in reversed(self._messages.get(room_id, [])):
                if m.author_id == author_id:
                    return m.model_copy(deep=True)
            return None

    def room_message_bytes(self, room_id: str) -> int:
        with self._lock:
            return sum(len(m.body.encode("utf-8")) for m in self._messages.get(room_id, []))
