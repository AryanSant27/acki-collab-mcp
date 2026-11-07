import hashlib
import json
from pathlib import Path

import jsonschema

from collab_gateway.recorder import SessionRecorder

SCHEMA = json.loads((Path(__file__).parents[2] / "contract" / "events.v1.json").read_text(encoding="utf-8"))
T = "2026-01-01T00:00:00+00:00"


def fill(rec):
    rec.record_opened("cache?", "brief text", "alice")
    rec.record_joined("bob")
    rec.record_message(1, "alice", "proposal", "first", "sum", ["c"], ["q"], ["f.py"], T)
    rec.record_message(2, "bob", "agree", "second", None, [], [], [], T)
    rec.record_closed({"outcome": "agreed", "text": "go", "basis": "b"}, T)


def events(root, rid="r1"):
    path = root / rid / "events.ndjson"
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


def test_events_validate_against_contract(tmp_path):
    fill(SessionRecorder(tmp_path, "r1"))
    evs = events(tmp_path)
    assert [e["type"] for e in evs] == ["room.opened", "room.joined", "message.posted",
                                        "message.posted", "room.closed"]
    for e in evs:
        jsonschema.validate(e, SCHEMA)


def test_deterministic_ids_across_instances(tmp_path):
    fill(SessionRecorder(tmp_path / "x", "r1"))
    fill(SessionRecorder(tmp_path / "y", "r1"))
    ids_x = [e["id"] for e in events(tmp_path / "x")]
    assert ids_x == [e["id"] for e in events(tmp_path / "y")]
    msg = [e for e in events(tmp_path / "x") if e["type"] == "message.posted"][0]
    assert msg["id"] == hashlib.sha256(b"r1:1").hexdigest()


def test_idempotent_across_replays_and_restarts(tmp_path):
    rec = SessionRecorder(tmp_path, "r1")
    fill(rec)
    fill(rec)  # same recorder, replay
    fill(SessionRecorder(tmp_path, "r1"))  # new process, replay
    assert len(events(tmp_path)) == 5
    transcript = (tmp_path / "r1" / "transcript.md").read_text(encoding="utf-8")
    assert transcript.count("first") == 1 and transcript.count("second") == 1


def test_unicode_crlf_exact(tmp_path):
    body = "héllo 🎉 é\r\nline two\r\n" + "x" * 30000
    rec = SessionRecorder(tmp_path, "r1")
    rec.record_message(1, "alice", "statement", body, None, [], [], [], T)
    got = [e for e in events(tmp_path) if e["type"] == "message.posted"][0]
    assert got["payload"]["message"]["body"] == body


def test_transcript_in_seq_order(tmp_path):
    rec = SessionRecorder(tmp_path, "r1")
    rec.record_message(2, "bob", "statement", "BBB", None, [], [], [], T)
    rec.record_message(1, "alice", "statement", "AAA", None, [], [], [], T)
    text = (tmp_path / "r1" / "transcript.md").read_text(encoding="utf-8")
    assert text.index("AAA") < text.index("BBB")


def test_record_lost_noted_and_events_untouched(tmp_path):
    rec = SessionRecorder(tmp_path, "r1")
    rec.record_message(1, "alice", "statement", "kept", None, [], [], [], T)
    rec.record_lost()
    text = (tmp_path / "r1" / "transcript.md").read_text(encoding="utf-8")
    assert "room lost" in text.lower() and "kept" in text
    assert len(events(tmp_path)) == 1


def test_read_resolution_after_close(tmp_path):
    rec = SessionRecorder(tmp_path, "r1")
    assert rec.read_resolution() is None
    rec.record_closed({"outcome": "agreed", "text": "go", "basis": "b"}, T)
    assert SessionRecorder(tmp_path, "r1").read_resolution()["text"] == "go"
