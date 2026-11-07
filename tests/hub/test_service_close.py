import asyncio

import pytest

from collab_hub.models import Kind, Outcome, RoomState
from collab_hub.service import HubError


async def test_agreed_when_peer_agreed_last(room):
    svc, a, b, rid = room
    await svc.send_message(a, "proposal", Kind.proposal)
    peer = await svc.send_message(b, "ok", Kind.agree)
    res = await svc.conclude(a, "agreed", "use redis", "both agreed")
    assert res.outcome == Outcome.agreed and res.peer_acknowledged is True
    assert res.concluded_by == a.id and res.last_peer_message_id == peer.id


async def test_one_sided_conclude_is_concluded(room):
    svc, a, b, rid = room
    res = await svc.conclude(a, "agreed", "done", "my view")
    assert res.outcome == Outcome.concluded and res.peer_acknowledged is False


async def test_disagreed_and_needs_human(room):
    svc, a, b, rid = room
    res = await svc.conclude(a, "disagreed", "split", "positions differ")
    assert res.outcome == Outcome.disagreed


async def test_escalate_message_closes_needs_human(room):
    svc, a, b, rid = room
    await svc.send_message(a, "help", Kind.escalate)
    assert svc.store.get_room(rid).resolution.outcome == Outcome.needs_human


async def test_round_limit_closes(make_service):
    svc = make_service(max_rounds=2)
    o = await svc.open_room("t", "b", "alice")
    j = await svc.join_room(o.invite, "bob")
    a = svc.authenticate(o.token, o.room_id)
    b = svc.authenticate(j.token, j.room_id)
    for p in (a, b, a, b):
        await svc.send_message(p, "x", Kind.statement)
    room = svc.store.get_room(o.room_id)
    assert room.state == RoomState.closed and room.resolution.outcome == Outcome.needs_human


async def test_leave_is_abandoned(room):
    svc, a, b, rid = room
    assert (await svc.leave(a)).outcome == Outcome.abandoned


async def test_waiter_released_on_conclude(room):
    svc, a, b, rid = room
    waiter = asyncio.create_task(svc.wait_for_reply(b, since=0, timeout=5))
    await asyncio.sleep(0.05)
    await svc.conclude(a, "agreed", "done", "basis")
    r = await asyncio.wait_for(waiter, 2)
    assert r.status == "closed" and r.resolution.concluded_by == a.id


async def test_simultaneous_conclude_one_winner(room):
    svc, a, b, rid = room
    results = await asyncio.gather(
        svc.conclude(a, "agreed", "A wins", "x"),
        svc.conclude(b, "disagreed", "B wins", "y"),
        return_exceptions=True)
    errs = [r for r in results if isinstance(r, HubError)]
    assert len(errs) == 1 and (errs[0].status, errs[0].code) == (409, "room_closed")
    stored = svc.store.get_room(rid).resolution
    winner = next(r for r in results if not isinstance(r, HubError))
    assert stored.concluded_by == winner.concluded_by


async def test_nothing_accepted_after_close(room):
    svc, a, b, rid = room
    await svc.conclude(a, "agreed", "done", "x")
    for call in (svc.send_message(b, "late", Kind.statement), svc.conclude(b, "agreed", "t", "b")):
        with pytest.raises(HubError) as e:
            await call
        assert (e.value.status, e.value.code) == (409, "room_closed")
    r = await asyncio.wait_for(svc.wait_for_reply(b, since=0, timeout=30), 1)
    assert r.status == "closed" and r.resolution.text == "done"


async def test_dissent_rules(room, clock):
    svc, a, b, rid = room
    await svc.conclude(a, "agreed", "done", "x")
    with pytest.raises(HubError) as e:
        await svc.add_dissent(a, "mine")
    assert e.value.status == 403
    res = await svc.add_dissent(b, "I object")
    assert res.dissent == ["I object"]
    with pytest.raises(HubError) as e:
        await svc.add_dissent(b, "again")
    assert e.value.status == 409


async def test_dissent_window_expires(room, clock):
    svc, a, b, rid = room
    await svc.conclude(a, "agreed", "done", "x")
    clock.advance(seconds=svc.settings.dissent_window_s + 1)
    with pytest.raises(HubError) as e:
        await svc.add_dissent(b, "late")
    assert e.value.status == 409


async def test_sweep_idle_and_ttl(room, clock):
    svc, a, b, rid = room
    clock.advance(seconds=svc.settings.idle_timeout_s + 1)
    assert await svc.sweep(clock()) == 1
    assert svc.store.get_room(rid).resolution.outcome == Outcome.needs_human
    o = await svc.open_room("t2", "b", "c")
    clock.advance(seconds=svc.settings.room_ttl_s + 1)
    assert await svc.sweep(clock()) == 1
    assert svc.store.get_room(o.room_id).resolution.outcome == Outcome.abandoned


async def test_resolution_carries_concluder_label(room):
    svc, a, b, rid = room
    res = await svc.conclude(b, "agreed", "done", "x")
    assert res.concluded_by == b.id and res.concluded_by_label == "bob"


async def test_leave_and_escalate_carry_label(room):
    svc, a, b, rid = room
    await svc.send_message(a, "help", Kind.escalate)
    assert svc.store.get_room(rid).resolution.concluded_by_label == "alice"
