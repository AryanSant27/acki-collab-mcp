import asyncio

import pytest

from collab_hub.models import Kind
from collab_hub.service import HubError


async def test_peer_receives_exact_body(room):
    svc, a, b, rid = room
    await svc.send_message(a, "hello", Kind.statement)
    r = await svc.wait_for_reply(b, since=0, timeout=1)
    assert r.status == "messages" and [m.body for m in r.messages] == ["hello"]
    assert r.next_since == 1


async def test_own_messages_not_returned(room):
    svc, a, b, rid = room
    await svc.send_message(a, "mine", Kind.statement)
    r = await svc.wait_for_reply(a, since=0, timeout=0.05)
    assert r.status == "timeout" and r.messages == []


async def test_waiter_woken_by_send(room):
    svc, a, b, rid = room
    waiter = asyncio.create_task(svc.wait_for_reply(b, since=0, timeout=5))
    await asyncio.sleep(0.05)
    await svc.send_message(a, "wake", Kind.statement)
    r = await asyncio.wait_for(waiter, 2)
    assert r.messages[0].body == "wake"


async def test_timeout_keeps_cursor(room):
    svc, a, b, rid = room
    r = await svc.wait_for_reply(b, since=0, timeout=0.05)
    assert (r.status, r.next_since) == ("timeout", 0)


async def test_since_beyond_max_is_timeout(room):
    svc, a, b, rid = room
    r = await svc.wait_for_reply(b, since=999, timeout=0.05)
    assert r.status == "timeout"


async def test_body_roundtrip_exact(room):
    svc, a, b, rid = room
    body = "héllo 🎉 é\r\nline2\r\n"
    await svc.send_message(a, body, Kind.statement)
    r = await svc.wait_for_reply(b, since=0, timeout=1)
    assert r.messages[0].body == body


async def test_size_limit_exact_boundary(room):
    svc, a, b, rid = room
    await svc.send_message(a, "x" * 32768, Kind.statement)
    with pytest.raises(HubError) as e:
        await svc.send_message(a, "x" * 32769, Kind.statement)
    assert (e.value.status, e.value.code) == (413, "too_large")
    multi = "é" * 16385  # 32770 bytes, fewer chars than the limit
    with pytest.raises(HubError):
        await svc.send_message(a, multi, Kind.statement)


async def test_client_msg_id_dedupes(room):
    svc, a, b, rid = room
    m1 = await svc.send_message(a, "once", Kind.statement, client_msg_id="k")
    m2 = await svc.send_message(a, "once", Kind.statement, client_msg_id="k")
    assert m1.id == m2.id
    r = await svc.wait_for_reply(b, since=0, timeout=1)
    assert len(r.messages) == 1


async def test_parsed_block_and_malformed(room):
    svc, a, b, rid = room
    good = 'text\n```acki\n{"kind":"challenge","summary":"s"}\n```'
    bad = "text\n```acki\n{oops\n```"
    m1 = await svc.send_message(a, good, Kind.statement)
    m2 = await svc.send_message(a, bad, Kind.statement)
    assert m1.kind == Kind.challenge and m1.parsed.summary == "s"
    assert m2.parsed is None and m2.parse_warning == "malformed acki block"
    r = await svc.wait_for_reply(b, since=0, timeout=1)
    assert len(r.messages) == 2 and r.messages[1].body == bad


async def test_send_before_active_rejected(svc):
    o = await svc.open_room("t", "b", "alice")
    a = svc.authenticate(o.token, o.room_id)
    with pytest.raises(HubError) as e:
        await svc.send_message(a, "early", Kind.statement)
    assert (e.value.status, e.value.code) == (409, "not_active")


async def test_timeout_clamped_to_poll_limit(make_service):
    svc = make_service(poll_timeout_s=0.05)
    o = await svc.open_room("t", "b", "alice")
    j = await svc.join_room(o.invite, "bob")
    b = svc.authenticate(j.token, j.room_id)
    r = await asyncio.wait_for(svc.wait_for_reply(b, since=0, timeout=1000), 2)
    assert r.status == "timeout"


async def test_rate_limit_per_participant(make_service, clock):
    svc = make_service(rate_limit_per_min=3, max_rounds=100)
    o = await svc.open_room("t", "b", "alice")
    j = await svc.join_room(o.invite, "bob")
    a = svc.authenticate(o.token, o.room_id)
    b = svc.authenticate(j.token, j.room_id)
    for _ in range(3):
        await svc.send_message(a, "x", Kind.statement)
    with pytest.raises(HubError) as e:
        await svc.send_message(a, "x", Kind.statement)
    assert (e.value.status, e.value.code) == (429, "rate_limited")
    await svc.send_message(b, "other participant unaffected", Kind.statement)
    clock.advance(seconds=61)
    await svc.send_message(a, "allowed again", Kind.statement)
