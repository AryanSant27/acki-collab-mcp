import asyncio
import json
import uuid
from datetime import datetime
from typing import Callable
from urllib.parse import urlparse
from urllib.request import url2pathname

import httpx

from .store import RoomStore

SCHEMA_ID = "acki.event/v1"


def build_event(type_: str, room_id: str, actor: str | None, payload: dict, now: datetime) -> dict:
    return {"schema": SCHEMA_ID, "id": uuid.uuid4().hex, "type": type_, "room_id": room_id,
            "occurred_at": now.isoformat(), "actor_label": actor, "payload": payload}


class EventDispatcher:
    """Delivers outbox events to an optional sink (file:// NDJSON or https webhook).
    At-least-once: an event is marked delivered only after the sink accepted it."""

    def __init__(self, store: RoomStore, sink: str | None, clock: Callable[[], datetime],
                 transport: httpx.AsyncBaseTransport | None = None, backoff: float = 0.5):
        self.store, self.sink, self.clock = store, sink, clock
        self.transport, self.backoff = transport, backoff

    async def deliver_pending(self) -> int:
        if not self.sink:
            return 0
        delivered = 0
        for row in self.store.pending_outbox():
            if not await self._deliver(row["payload"]):
                break  # keep order; retry on the next pass
            self.store.mark_delivered(row["id"], self.clock())
            delivered += 1
        return delivered

    async def _deliver(self, event: dict) -> bool:
        parsed = urlparse(self.sink)
        if parsed.scheme == "file":
            path = url2pathname(parsed.path)
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
            return True
        if parsed.scheme in ("http", "https"):
            async with httpx.AsyncClient(transport=self.transport, timeout=10.0) as c:
                for attempt in range(3):
                    try:
                        r = await c.post(self.sink, json=event)
                        if r.status_code < 300:
                            return True
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(self.backoff * (2 ** attempt))
            return False
        return False
