from datetime import datetime, timedelta, timezone

import pytest

from collab_hub.models import Message, Outcome, Participant, Resolution, Room
from collab_hub.config import Settings
from collab_hub.memory_store import MemoryRoomStore
from collab_hub.store import SqliteRoomStore, make_store

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def mkroom(rid="r1"):
    return Room(id=rid, topic="t", brief="b", created_at=NOW, last_activity=NOW)


def mkmsg(rid, mid, author="a", body="hi"):
    return Message(id=mid, room_id=rid, author_id=author, body=body, created_at=NOW)


@pytest.fixture(params=["sqlite", "memory"])
def store(request, tmp_path):
    s = SqliteRoomStore(str(tmp_path / "t.db")) if request.param == "sqlite" else MemoryRoomStore()
    s.create_room(mkroom("r1"))
    s.create_room(mkroom("r2"))
    return s


def test_seq_per_room(store):
    seqs = [store.append_message(mkmsg("r1", f"m{i}"), None).seq for i in range(3)]
    assert seqs == [1, 2, 3]
    assert store.append_message(mkmsg("r2", "x"), None).seq == 1


def test_client_msg_id_dedupes(store):
    a = store.append_message(mkmsg("r1", "m1"), "k1")
    b = store.append_message(mkmsg("r1", "m2"), "k1")
    assert a.id == b.id == "m1"
    assert len(store.messages_after("r1", 0)) == 1


def test_invite_single_use_and_expiry(store):
    store.put_invite("h1", "r1", NOW + timedelta(hours=1))
    assert store.consume_invite("h1", NOW) == "r1"
    assert store.consume_invite("h1", NOW) is None
    store.put_invite("h2", "r1", NOW + timedelta(hours=1))
    assert store.consume_invite("h2", NOW + timedelta(hours=2)) is None


def test_close_room_compare_and_set(store):
    res = Resolution(outcome=Outcome.agreed)
    assert store.close_room("r1", res, NOW) is True
    assert store.close_room("r1", res, NOW) is False
    assert store.get_room("r1").resolution.outcome == Outcome.agreed


def test_dissent_appended(store):
    store.close_room("r1", Resolution(outcome=Outcome.concluded), NOW)
    store.append_dissent("r1", "I object")
    assert store.get_room("r1").resolution.dissent == ["I object"]


def test_persistence_across_reopen(tmp_path):
    path = str(tmp_path / "p.db")
    s = SqliteRoomStore(path)
    s.create_room(mkroom())
    s.append_message(mkmsg("r1", "m1", body="héllo 🎉\r\n"), None)
    s2 = SqliteRoomStore(path)
    assert s2.messages_after("r1", 0)[0].body == "héllo 🎉\r\n"


def test_participants_and_counts(store):
    p = Participant(id="a", room_id="r1", label="A", token_hash="th", joined_at=NOW, last_seen=NOW)
    store.add_participant(p)
    assert store.get_participant_by_token_hash("th").id == "a"
    store.append_message(mkmsg("r1", "m1", author="a"), None)
    assert store.count_messages_by_author("r1") == {"a": 1}
    assert store.last_message_by("r1", "a").id == "m1"


def test_delete_room_removes_everything(store):
    p = Participant(id="a", room_id="r1", label="A", token_hash="th", joined_at=NOW, last_seen=NOW)
    store.add_participant(p)
    store.put_invite("ih", "r1", NOW + timedelta(hours=1))
    store.append_message(mkmsg("r1", "m1", author="a"), "k")
    store.delete_room("r1")
    assert store.get_room("r1") is None
    assert store.get_participant_by_token_hash("th") is None
    assert store.messages_after("r1", 0) == []
    assert store.consume_invite("ih", NOW) is None
    assert store.get_room("r2") is not None


def test_room_bytes_and_live_count(store):
    store.append_message(mkmsg("r1", "m1", body="héllo"), None)  # 6 bytes in utf-8
    assert store.room_message_bytes("r1") == 6 and store.room_message_bytes("r2") == 0
    assert store.count_live_rooms() == 2
    store.close_room("r1", Resolution(outcome=Outcome.agreed), NOW)
    assert store.count_live_rooms() == 1


def test_store_mutation_isolation(store):
    room = store.get_room("r1")
    room.topic = "mutated locally"
    assert store.get_room("r1").topic == "t"


def test_make_store_selects_backend(tmp_path):
    assert isinstance(make_store(Settings(store="memory", db_path=str(tmp_path / "x.db"))), MemoryRoomStore)
    assert isinstance(make_store(Settings(store="sqlite", db_path=str(tmp_path / "x.db"))), SqliteRoomStore)


def test_memory_mode_creates_no_files(tmp_path):
    s = make_store(Settings(store="memory", db_path=str(tmp_path / "x.db")))
    s.create_room(mkroom())
    s.append_message(mkmsg("r1", "m1"), None)
    assert list(tmp_path.iterdir()) == []
