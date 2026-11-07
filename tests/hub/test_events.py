import json
from pathlib import Path

import httpx
import jsonschema

from collab_hub.events import EventDispatcher
from collab_hub.models import Kind

SCHEMA = json.loads((Path(__file__).parents[2] / "contract" / "events.v1.json").read_text(encoding="utf-8"))


async def run_flow(svc):
    o = await svc.open_room("t", "brief", "alice")
    j = await svc.join_room(o.invite, "bob")
    a = svc.authenticate(o.token, o.room_id)
    b = svc.authenticate(j.token, j.room_id)
    await svc.send_message(a, "héllo", Kind.proposal)
    await svc.send_message(b, "ok", Kind.agree)
    await svc.conclude(a, "agreed", "done", "basis")


async def test_events_validate_against_contract(svc):
    await run_flow(svc)
    events = [e["payload"] for e in svc.store.pending_outbox()]
    assert [e["type"] for e in events] == [
        "room.opened", "room.joined", "message.posted", "message.posted", "room.closed"]
    for e in events:
        jsonschema.validate(e, SCHEMA)
    assert events[2]["payload"]["message"]["body"] == "héllo"
    assert events[4]["payload"]["resolution"]["outcome"] == "agreed"


async def test_no_sink_delivers_nothing_but_records(svc):
    await run_flow(svc)
    d = EventDispatcher(svc.store, None, svc.clock)
    assert await d.deliver_pending() == 0
    assert len(svc.store.pending_outbox()) == 5


async def test_file_sink_ndjson(svc, tmp_path):
    await run_flow(svc)
    target = tmp_path / "events.ndjson"
    d = EventDispatcher(svc.store, target.as_uri(), svc.clock)
    assert await d.deliver_pending() == 5
    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 5 and json.loads(lines[0])["schema"] == "acki.event/v1"
    assert svc.store.pending_outbox() == []


async def test_webhook_failure_then_retry_same_ids(svc):
    await run_flow(svc)
    seen, ok = [], {"v": False}

    def handler(request):
        seen.append(json.loads(request.content)["id"])
        return httpx.Response(200 if ok["v"] else 500)

    d = EventDispatcher(svc.store, "https://sink.example/hook", svc.clock,
                        transport=httpx.MockTransport(handler), backoff=0.0)
    assert await d.deliver_pending() == 0
    assert len(svc.store.pending_outbox()) == 5
    first_ids = set(seen)
    seen.clear()
    ok["v"] = True
    assert await d.deliver_pending() == 5
    assert first_ids <= set(seen) and len(set(seen)) == 5  # failed event keeps its id on redelivery
    assert svc.store.pending_outbox() == []


def test_no_sibling_import():
    src = Path(__file__).parents[2] / "src"
    for f in src.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert "acki_knowledge" not in text and "knowledge_graph" not in text, f
