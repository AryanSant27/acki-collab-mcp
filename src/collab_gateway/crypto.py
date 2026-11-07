"""End-to-end encryption helpers. The hub never sees the key: it travels only inside the invite."""
import base64
import binascii
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_B64 = re.compile(r"^[A-Za-z0-9_-]+$")
KEY_BYTES = 32
NONCE_BYTES = 12


class InvalidInvite(Exception):
    pass


class Undecryptable(Exception):
    pass


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(s: str) -> bytes:
    if not s or not _B64.match(s):
        raise ValueError("bad base64url")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def new_key() -> bytes:
    return os.urandom(KEY_BYTES)


def make_invite(code: str, key: bytes) -> str:
    return f"{code}.{_b64e(key)}"


def split_invite(invite: str) -> tuple[str, bytes]:
    parts = (invite or "").strip().split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise InvalidInvite("invite must look like <code>.<key>")
    try:
        key = _b64d(parts[1])
    except (ValueError, binascii.Error):
        raise InvalidInvite("invite key is not valid base64url") from None
    if len(key) != KEY_BYTES:
        raise InvalidInvite("invite key has the wrong length")
    return parts[0], key


def seal(key: bytes, plaintext: str, aad: str) -> str:
    nonce = os.urandom(NONCE_BYTES)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return f"v1.{_b64e(nonce)}.{_b64e(ct)}"


def open_wire(key: bytes, wire: str, aad: str) -> str:
    try:
        version, nonce_s, ct_s = wire.split(".")
        if version != "v1":
            raise ValueError("unknown version")
        nonce, ct = _b64d(nonce_s), _b64d(ct_s)
        if len(nonce) != NONCE_BYTES:
            raise ValueError("bad nonce")
        return AESGCM(key).decrypt(nonce, ct, aad.encode("utf-8")).decode("utf-8")
    except (ValueError, binascii.Error, InvalidTag, UnicodeDecodeError, AttributeError) as e:
        raise Undecryptable(str(e)) from None
