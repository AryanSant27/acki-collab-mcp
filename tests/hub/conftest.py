from datetime import datetime, timedelta, timezone

import pytest

from collab_hub.config import Settings
from collab_hub.service import RoomService
from collab_hub.store import SqliteRoomStore


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make_service(tmp_path, clock):
    def _make(**overrides):
        settings = Settings(db_path=str(tmp_path / "svc.db"), **overrides)
        return RoomService(SqliteRoomStore(settings.db_path), settings, clock)
    return _make


@pytest.fixture
def svc(make_service):
    return make_service()


@pytest.fixture
async def room(svc):
    """Active room: returns (service, a, b, room_id) with authenticated participants."""
    opened = await svc.open_room("topic", "brief", "alice")
    joined = await svc.join_room(opened.invite, "bob")
    a = svc.authenticate(opened.token, opened.room_id)
    b = svc.authenticate(joined.token, joined.room_id)
    return svc, a, b, opened.room_id
