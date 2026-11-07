import json

from collab_hub.parser import parse_acki_block


def blk(d, raw=None):
    return "My answer.\n```acki\n" + (raw if raw is not None else json.dumps(d)) + "\n```\n"


def test_valid_block():
    p, w = parse_acki_block(blk({"kind": "challenge", "summary": "s", "claims": ["x"]}))
    assert w is None and p.kind.value == "challenge" and p.summary == "s" and p.claims == ["x"]


def test_no_block():
    assert parse_acki_block("plain text") == (None, None)


def test_malformed_json():
    assert parse_acki_block(blk(None, raw="{nope")) == (None, "malformed acki block")


def test_unknown_kind():
    p, w = parse_acki_block(blk({"kind": "foo"}))
    assert p.kind is None and w == "unknown kind: foo"


def test_summary_truncated():
    p, _ = parse_acki_block(blk({"summary": "a" * 400}))
    assert len(p.summary) == 280


def test_too_large():
    p, w = parse_acki_block(blk(None, raw=json.dumps({"claims": ["x" * 20000]})))
    assert p is None and w == "acki block too large"


def test_last_block_wins():
    body = blk({"summary": "first"}) + blk({"summary": "second"})
    p, _ = parse_acki_block(body)
    assert p.summary == "second"
