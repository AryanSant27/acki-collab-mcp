import json
import re

from pydantic import ValidationError

from .models import Kind, ParsedBlock

_BLOCK = re.compile(r"```acki[ \t]*\r?\n(.*?)\r?\n?```", re.DOTALL)
MAX_BLOCK_BYTES = 8192
MAX_SUMMARY = 280


def parse_acki_block(body: str) -> tuple[ParsedBlock | None, str | None]:
    """Parse the last fenced ```acki JSON block. Never raises."""
    matches = _BLOCK.findall(body)
    if not matches:
        return None, None
    raw = matches[-1]
    if len(raw.encode("utf-8")) > MAX_BLOCK_BYTES:
        return None, "acki block too large"
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None, "malformed acki block"
    except ValueError:
        return None, "malformed acki block"
    warning = None
    kind = data.get("kind")
    if kind is not None and kind not in {k.value for k in Kind}:
        warning = f"unknown kind: {kind}"
        data["kind"] = None
    if isinstance(data.get("summary"), str):
        data["summary"] = data["summary"][:MAX_SUMMARY]
    try:
        return ParsedBlock(**data), warning
    except (ValidationError, TypeError):
        return None, "malformed acki block"
