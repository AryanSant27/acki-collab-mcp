from collab_hub.config import Settings
from collab_hub.models import Kind, Outcome, RoomState


def test_kind_values_match_spec():
    assert {k.value for k in Kind} == {
        "statement", "question", "challenge", "proposal", "agree", "conclude", "escalate"}
    assert {o.value for o in Outcome} == {
        "agreed", "concluded", "disagreed", "needs_human", "abandoned"}
    assert {s.value for s in RoomState} == {"open", "active", "closed"}


def test_settings_defaults():
    s = Settings()
    assert (s.max_rounds, s.max_body_bytes, s.idle_timeout_s, s.room_ttl_s) == (8, 32768, 1800, 86400)
    assert (s.invite_ttl_s, s.dissent_window_s, s.poll_timeout_s) == (86400, 600, 45)
    assert s.event_sink is None
