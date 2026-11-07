from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class RoomState(str, Enum):
    open = "open"
    active = "active"
    closed = "closed"


class Kind(str, Enum):
    statement = "statement"
    question = "question"
    challenge = "challenge"
    proposal = "proposal"
    agree = "agree"
    conclude = "conclude"
    escalate = "escalate"


class Outcome(str, Enum):
    agreed = "agreed"
    concluded = "concluded"
    disagreed = "disagreed"
    needs_human = "needs_human"
    abandoned = "abandoned"


class ParsedBlock(BaseModel):
    kind: Kind | None = None
    summary: str | None = None
    claims: list[str] = Field(default_factory=list)
    asks: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


class Message(BaseModel):
    id: str
    room_id: str
    seq: int = 0
    author_id: str
    kind: Kind = Kind.statement
    body: str
    parsed: ParsedBlock | None = None
    parse_warning: str | None = None
    created_at: datetime


class Resolution(BaseModel):
    outcome: Outcome
    text: str = ""
    basis: str = ""
    concluded_by: str | None = None
    concluded_by_label: str | None = None
    peer_acknowledged: bool = False
    last_peer_message_id: str | None = None
    closed_at: datetime | None = None
    dissent: list[str] = Field(default_factory=list)


class Participant(BaseModel):
    id: str
    room_id: str
    label: str
    token_hash: str
    joined_at: datetime
    last_seen: datetime


class Room(BaseModel):
    id: str
    topic: str
    brief: str
    state: RoomState = RoomState.open
    created_at: datetime
    closed_at: datetime | None = None
    last_activity: datetime
    resolution: Resolution | None = None
