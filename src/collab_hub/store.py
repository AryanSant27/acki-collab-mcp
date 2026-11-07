import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Protocol

from .models import Message, Participant, ParsedBlock, Resolution, Room


def _ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


class RoomStore(Protocol):
    def create_room(self, room: Room) -> None: ...
    def get_room(self, room_id: str) -> Room | None: ...
    def update_room(self, room: Room) -> None: ...
    def list_unclosed_rooms(self) -> list[Room]: ...
    def add_participant(self, p: Participant) -> None: ...
    def get_participant_by_token_hash(self, h: str) -> Participant | None: ...
    def list_participants(self, room_id: str) -> list[Participant]: ...
    def touch_participant(self, participant_id: str, ts: datetime) -> None: ...
    def put_invite(self, code_hash: str, room_id: str, expires_at: datetime) -> None: ...
    def consume_invite(self, code_hash: str, now: datetime) -> str | None: ...
    def append_message(self, m: Message, client_msg_id: str | None) -> Message: ...
    def has_client_msg(self, room_id: str, author_id: str, client_msg_id: str) -> bool: ...
    def messages_after(self, room_id: str, seq: int, limit: int = 100) -> list[Message]: ...
    def count_messages_by_author(self, room_id: str) -> dict[str, int]: ...
    def last_message_by(self, room_id: str, author_id: str) -> Message | None: ...
    def close_room(self, room_id: str, resolution: Resolution, now: datetime) -> bool: ...
    def append_dissent(self, room_id: str, text: str) -> None: ...
    def append_outbox(self, type_: str, payload: dict, now: datetime) -> int: ...
    def pending_outbox(self, limit: int = 100) -> list[dict]: ...
    def mark_delivered(self, outbox_id: int, now: datetime) -> None: ...


SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms(
  id TEXT PRIMARY KEY, topic TEXT, brief TEXT, state TEXT, created_at TEXT,
  closed_at TEXT, last_activity TEXT, resolution_json TEXT);
CREATE TABLE IF NOT EXISTS participants(
  id TEXT PRIMARY KEY, room_id TEXT, label TEXT, token_hash TEXT UNIQUE,
  joined_at TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id TEXT PRIMARY KEY, room_id TEXT, seq INTEGER, author_id TEXT, kind TEXT, body TEXT,
  parsed_json TEXT, parse_warning TEXT, created_at TEXT, client_msg_id TEXT,
  UNIQUE(room_id, seq), UNIQUE(room_id, author_id, client_msg_id));
CREATE TABLE IF NOT EXISTS invites(
  code_hash TEXT PRIMARY KEY, room_id TEXT, expires_at TEXT, used_at TEXT);
CREATE TABLE IF NOT EXISTS events_outbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT, payload_json TEXT,
  created_at TEXT, delivered_at TEXT);
"""


class SqliteRoomStore:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)

    # rooms
    def _room(self, r: sqlite3.Row) -> Room:
        res = json.loads(r["resolution_json"]) if r["resolution_json"] else None
        return Room(id=r["id"], topic=r["topic"], brief=r["brief"], state=r["state"],
                    created_at=_dt(r["created_at"]), closed_at=_dt(r["closed_at"]),
                    last_activity=_dt(r["last_activity"]),
                    resolution=Resolution(**res) if res else None)

    def create_room(self, room: Room) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO rooms VALUES(?,?,?,?,?,?,?,?)",
                (room.id, room.topic, room.brief, room.state.value, _ts(room.created_at),
                 None, _ts(room.last_activity), None))

    def get_room(self, room_id: str) -> Room | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM rooms WHERE id=?", (room_id,)).fetchone()
        return self._room(r) if r else None

    def update_room(self, room: Room) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE rooms SET state=?, last_activity=? WHERE id=? AND state!='closed'",
                (room.state.value, _ts(room.last_activity), room.id))

    def list_unclosed_rooms(self) -> list[Room]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM rooms WHERE state!='closed'").fetchall()
        return [self._room(r) for r in rows]

    def close_room(self, room_id: str, resolution: Resolution, now: datetime) -> bool:
        resolution = resolution.model_copy(update={"closed_at": now})
        with self._lock:
            cur = self._db.execute(
                "UPDATE rooms SET state='closed', closed_at=?, resolution_json=? "
                "WHERE id=? AND state!='closed'",
                (_ts(now), resolution.model_dump_json(), room_id))
            return cur.rowcount == 1

    def append_dissent(self, room_id: str, text: str) -> None:
        with self._lock:
            res = self.get_room(room_id).resolution
            res.dissent.append(text)
            self._db.execute("UPDATE rooms SET resolution_json=? WHERE id=?",
                             (res.model_dump_json(), room_id))

    # participants
    def _part(self, r: sqlite3.Row) -> Participant:
        return Participant(id=r["id"], room_id=r["room_id"], label=r["label"],
                           token_hash=r["token_hash"], joined_at=_dt(r["joined_at"]),
                           last_seen=_dt(r["last_seen"]))

    def add_participant(self, p: Participant) -> None:
        with self._lock:
            self._db.execute("INSERT INTO participants VALUES(?,?,?,?,?,?)",
                             (p.id, p.room_id, p.label, p.token_hash, _ts(p.joined_at), _ts(p.last_seen)))

    def get_participant_by_token_hash(self, h: str) -> Participant | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM participants WHERE token_hash=?", (h,)).fetchone()
        return self._part(r) if r else None

    def list_participants(self, room_id: str) -> list[Participant]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM participants WHERE room_id=? ORDER BY joined_at, id",
                                    (room_id,)).fetchall()
        return [self._part(r) for r in rows]

    def touch_participant(self, participant_id: str, ts: datetime) -> None:
        with self._lock:
            self._db.execute("UPDATE participants SET last_seen=? WHERE id=?", (_ts(ts), participant_id))

    # invites
    def put_invite(self, code_hash: str, room_id: str, expires_at: datetime) -> None:
        with self._lock:
            self._db.execute("INSERT INTO invites VALUES(?,?,?,NULL)", (code_hash, room_id, _ts(expires_at)))

    def consume_invite(self, code_hash: str, now: datetime) -> str | None:
        with self._lock:
            cur = self._db.execute(
                "UPDATE invites SET used_at=? WHERE code_hash=? AND used_at IS NULL AND expires_at>?",
                (_ts(now), code_hash, _ts(now)))
            if cur.rowcount != 1:
                return None
            return self._db.execute("SELECT room_id FROM invites WHERE code_hash=?",
                                    (code_hash,)).fetchone()["room_id"]

    # messages
    def _msg(self, r: sqlite3.Row) -> Message:
        return Message(id=r["id"], room_id=r["room_id"], seq=r["seq"], author_id=r["author_id"],
                       kind=r["kind"], body=r["body"],
                       parsed=ParsedBlock(**json.loads(r["parsed_json"])) if r["parsed_json"] else None,
                       parse_warning=r["parse_warning"], created_at=_dt(r["created_at"]))

    def append_message(self, m: Message, client_msg_id: str | None) -> Message:
        with self._lock:
            if client_msg_id is not None:
                r = self._db.execute(
                    "SELECT * FROM messages WHERE room_id=? AND author_id=? AND client_msg_id=?",
                    (m.room_id, m.author_id, client_msg_id)).fetchone()
                if r:
                    return self._msg(r)
            seq = self._db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM messages WHERE room_id=?",
                                   (m.room_id,)).fetchone()[0]
            self._db.execute(
                "INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)",
                (m.id, m.room_id, seq, m.author_id, m.kind.value, m.body,
                 m.parsed.model_dump_json() if m.parsed else None, m.parse_warning,
                 _ts(m.created_at), client_msg_id))
            return m.model_copy(update={"seq": seq})

    def has_client_msg(self, room_id: str, author_id: str, client_msg_id: str) -> bool:
        with self._lock:
            return self._db.execute(
                "SELECT 1 FROM messages WHERE room_id=? AND author_id=? AND client_msg_id=?",
                (room_id, author_id, client_msg_id)).fetchone() is not None

    def messages_after(self, room_id: str, seq: int, limit: int = 100) -> list[Message]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM messages WHERE room_id=? AND seq>? ORDER BY seq LIMIT ?",
                (room_id, seq, limit)).fetchall()
        return [self._msg(r) for r in rows]

    def count_messages_by_author(self, room_id: str) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT author_id, COUNT(*) c FROM messages WHERE room_id=? GROUP BY author_id",
                (room_id,)).fetchall()
        return {r["author_id"]: r["c"] for r in rows}

    def last_message_by(self, room_id: str, author_id: str) -> Message | None:
        with self._lock:
            r = self._db.execute(
                "SELECT * FROM messages WHERE room_id=? AND author_id=? ORDER BY seq DESC LIMIT 1",
                (room_id, author_id)).fetchone()
        return self._msg(r) if r else None

    # outbox
    def append_outbox(self, type_: str, payload: dict, now: datetime) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO events_outbox(type,payload_json,created_at) VALUES(?,?,?)",
                (type_, json.dumps(payload), _ts(now)))
            return cur.lastrowid

    def pending_outbox(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM events_outbox WHERE delivered_at IS NULL ORDER BY id LIMIT ?",
                (limit,)).fetchall()
        return [{"id": r["id"], "type": r["type"], "payload": json.loads(r["payload_json"]),
                 "created_at": r["created_at"]} for r in rows]

    def mark_delivered(self, outbox_id: int, now: datetime) -> None:
        with self._lock:
            self._db.execute("UPDATE events_outbox SET delivered_at=? WHERE id=?", (_ts(now), outbox_id))
