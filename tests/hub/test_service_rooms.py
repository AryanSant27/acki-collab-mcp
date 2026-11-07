from datetime import timedelta

import pytest

from collab_hub.models import RoomState
from collab_hub.service import HubError


async def test_open_then_join_activates(svc):
    o = await svc.open_room("t", "brief", "alice")
    assert svc.store.get_room(o.room_id).state == RoomState.open
    j = await svc.join_room(o.invite, "bob")
    assert j.room_id == o.room_id and j.topic == "t" and j.brief == "brief"
    assert svc.store.get_room(o.room_id).state == RoomState.active


async def test_invite_single_use(svc):
    o = await svc.open_room("t", "b", "alice")
    await svc.join_room(o.invite, "bob")
    with pytest.raises(HubError) as e:
        await svc.join_room(o.invite, "mallory")
    assert (e.value.status, e.value.code) == (404, "not_found")


async def test_expired_invite(svc, clock):
    o = await svc.open_room("t", "b", "alice")
    clock.advance(seconds=svc.settings.invite_ttl_s + 1)
    with pytest.raises(HubError) as e:
        await svc.join_room(o.invite, "bob")
    assert e.value.status == 404


async def test_forged_invite_and_full_room(room):
    svc, a, b, rid = room
    with pytest.raises(HubError):
        await svc.join_room("forged", "x")
    # even a valid-looking extra invite cannot add a third participant
    from collab_hub.service import _hash
    svc.store.put_invite(_hash("extra"), rid, svc.clock() + timedelta(hours=1))
    with pytest.raises(HubError) as e:
        await svc.join_room("extra", "carol")
    assert e.value.status == 404


async def test_token_wrong_room_matches_unknown_token(room):
    svc, a, b, rid = room
    other = await svc.open_room("t2", "b2", "carol")
    with pytest.raises(HubError) as e1:
        svc.authenticate(other.token, rid)
    with pytest.raises(HubError) as e2:
        svc.authenticate("nonsense", rid)
    assert (e1.value.status, e1.value.code) == (e2.value.status, e2.value.code) == (404, "not_found")


async def test_tokens_stored_hashed(room):
    svc, a, b, rid = room
    assert a.token_hash and svc.store.get_participant_by_token_hash(a.token_hash).id == a.id
    opened = await svc.open_room("x", "y", "z")
    assert svc.store.get_participant_by_token_hash(opened.token) is None
