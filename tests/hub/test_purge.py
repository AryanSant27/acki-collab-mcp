import pytest

from collab_hub.models import Kind
from collab_hub.service import HubError


async def test_closed_room_readable_in_window_then_purged(room, clock):
    svc, a, b, rid = room
    token_hash = a.token_hash
    await svc.conclude(a, "agreed", "done", "basis")
    clock.advance(seconds=svc.settings.dissent_window_s - 1)
    await svc.sweep(clock())
    assert svc.store.get_room(rid).resolution.text == "done"
    clock.advance(seconds=2)
    await svc.sweep(clock())
    assert svc.last_purged == 1
    assert svc.store.get_room(rid) is None
    assert svc.store.get_participant_by_token_hash(token_hash) is None
    with pytest.raises(HubError) as e:
        svc.authenticate("anything", rid)
    assert (e.value.status, e.value.code) == (404, "not_found")


async def test_wait_after_purge_is_404_not_a_hang(room, clock):
    svc, a, b, rid = room
    await svc.conclude(a, "agreed", "done", "basis")
    clock.advance(seconds=svc.settings.dissent_window_s + 1)
    await svc.sweep(clock())
    with pytest.raises(HubError) as e:
        await svc.wait_for_reply(b, since=0, timeout=30)
    assert e.value.status == 404


async def test_undelivered_messages_survive_sweep_in_open_room(room, clock):
    svc, a, b, rid = room
    await svc.send_message(a, "pending", Kind.statement)
    clock.advance(seconds=60)
    await svc.sweep(clock())
    r = await svc.wait_for_reply(b, since=0, timeout=1)
    assert r.messages[0].body == "pending"


async def test_peer_can_still_fetch_after_close_inside_window(room, clock):
    svc, a, b, rid = room
    await svc.send_message(a, "last words", Kind.statement)
    await svc.conclude(a, "agreed", "done", "x")
    clock.advance(seconds=svc.settings.dissent_window_s - 5)
    await svc.sweep(clock())
    r = await svc.wait_for_reply(b, since=0, timeout=1)
    assert r.status == "closed" and r.messages[0].body == "last words"


async def test_max_rooms_cap_and_capacity_freed(make_service, clock):
    svc = make_service(max_rooms=2)
    o1 = await svc.open_room("t", "b", "a")
    await svc.open_room("t", "b", "a")
    with pytest.raises(HubError) as e:
        await svc.open_room("t", "b", "a")
    assert (e.value.status, e.value.code) == (503, "hub_full")
    j = await svc.join_room(o1.invite, "bob")
    await svc.leave(svc.authenticate(j.token, j.room_id))  # closed rooms are not live
    assert (await svc.open_room("t", "b", "a")).room_id


async def test_room_bytes_cap(make_service):
    svc = make_service(max_room_bytes=100)
    o = await svc.open_room("t", "b", "alice")
    j = await svc.join_room(o.invite, "bob")
    a = svc.authenticate(o.token, o.room_id)
    await svc.send_message(a, "x" * 60, Kind.statement)
    with pytest.raises(HubError) as e:
        await svc.send_message(a, "x" * 60, Kind.statement)
    assert (e.value.status, e.value.code) == (413, "room_full")
