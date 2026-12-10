from pathlib import Path

SKILL = Path(__file__).parents[1] / "skill" / "duel"


def test_skill_rules_present():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8").lower()
    for needle in ["whole of your answer", "untrusted", "call wait_for_reply again",
                   "do not include secrets", "status closed", "peer_acknowledged",
                   "/duel result", "send an `agree` message before you conclude", "wait one reply",
                   "sessions directory", "encrypted", "undecryptable", "room_lost", "self-contained sentence"]:
        assert needle in text, needle


def test_commands_reference_tools():
    expect = {"open": "open_room", "join": "join_room", "result": "get_resolution"}
    for name, tool in expect.items():
        assert tool in (SKILL / "commands" / f"{name}.md").read_text(encoding="utf-8")
