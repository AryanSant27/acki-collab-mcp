import base64

import pytest

from collab_gateway.crypto import (InvalidInvite, Undecryptable, make_invite, new_key,
                                   open_wire, seal, split_invite)

AAD = "room|author|statement"


def test_roundtrip_unicode():
    k = new_key()
    text = "héllo 🎉 é\r\nline2"
    assert open_wire(k, seal(k, text, AAD), AAD) == text


def test_key_is_32_bytes():
    assert len(new_key()) == 32


def test_wire_format():
    wire = seal(new_key(), "x", AAD)
    assert wire.startswith("v1.") and len(wire.split(".")) == 3


def test_nonce_unique():
    k = new_key()
    assert seal(k, "same", AAD) != seal(k, "same", AAD)


def test_wrong_key_undecryptable():
    wire = seal(new_key(), "secret", AAD)
    with pytest.raises(Undecryptable):
        open_wire(new_key(), wire, AAD)


def test_wrong_aad_undecryptable():
    k = new_key()
    wire = seal(k, "x", "r|a|statement")
    with pytest.raises(Undecryptable):
        open_wire(k, wire, "r|a|agree")


def test_tampered_ciphertext_undecryptable():
    k = new_key()
    v, nonce, ct = seal(k, "hello world", AAD).split(".")
    raw = bytearray(base64.urlsafe_b64decode(ct + "=" * (-len(ct) % 4)))
    raw[0] ^= 1
    bad = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
    with pytest.raises(Undecryptable):
        open_wire(k, f"{v}.{nonce}.{bad}", AAD)


@pytest.mark.parametrize("wire", ["", "v1", "v1.a", "v2.a.b", "v1.!!.??", "garbage"])
def test_malformed_wire_undecryptable(wire):
    with pytest.raises(Undecryptable):
        open_wire(new_key(), wire, AAD)


def test_invite_roundtrip():
    k = new_key()
    assert split_invite(make_invite("abc_-D", k)) == ("abc_-D", k)


@pytest.mark.parametrize("bad", ["abc", "abc.", ".key", "a.b.c", "abc.!!notbase64",
                                 "abc." + base64.urlsafe_b64encode(b"short").decode()])
def test_invite_invalid(bad):
    with pytest.raises(InvalidInvite):
        split_invite(bad)
