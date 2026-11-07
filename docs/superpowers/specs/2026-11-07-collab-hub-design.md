# Collab Hub: head-to-head Claude Code sessions - Design

Status: draft for approval, 2026-11-07
Repo: `acki-collab-mcp` (part 1 of 2; sibling: `acki-knowledge-graph`)
Background: `docs/concept.md` (ACKI concept; this spec covers only the collaboration module, MVP phases 1-2 narrowed)

## 1. Intent

Today two people each run a Claude Code session and shuttle answers between the chats by copy and paste. This project removes the human courier. Each user's session is *forked* into a shared "room". The two forked agents exchange full responses through a remote hub until one reaches a conclusion. The room then closes, and both users return to their untouched main sessions carrying a written resolution.

Why: the user is the slow, error-prone transport layer between two agents that could settle most differences themselves. Humans stay in charge of the outcome (they can override) but not of the logistics.

## 2. Goals, non-goals, anti-goals

Goals
- Two agent sessions (one per user, possibly different machines) hold a multi-turn exchange with no human pasting.
- The exchange ends in an explicit, recorded resolution.
- Works as a fork: the main session is never polluted by the back-and-forth; the user returns to it afterwards.
- Runs fully standalone. Zero dependency on the knowledge-graph repo.
- Self-hostable with one `docker run`; trivially runnable locally for development.

Non-goals (v1)
- More than two participants per room.
- Knowledge extraction, search over past rooms, graph storage (that is the sibling repo).
- Automatic code changes based on a resolution.
- A web UI. (A read-only transcript view is a candidate follow-up.)
- Pushing messages into a session that is not currently waiting (not possible with MCP; see 4.3).

Anti-goals (would be a failure even if it "works")
- Agents looping forever or burning tokens in circular debate.
- A premature one-sided close that silently loses the other agent's objection.
- Treating agent agreement as proof. A resolution records who concluded and on what basis; it is not a verdict.
- Coupling: if either repo cannot run without the other, the design has failed.

## 3. Approaches considered

| | A. Self-hosted HTTP hub + SQLite | B. Same hub on Postgres | C. Managed edge (Durable Objects) |
|---|---|---|---|
| Setup | one container | container + database | platform account, different stack |
| Fit for 2 users | right-sized | oversized | right-sized |
| Local dev | trivial | needs Postgres | awkward |
| Lock-in | none | none | high |
| Later growth | storage interface permits swap | already there | rewrite to leave |

**Chosen: A** (user decision), with storage behind an interface so Postgres can replace SQLite without touching the protocol layer.

## 4. Architecture

```
 User 1 main session                         User 2 main session
        | fork                                      | fork
        v                                           v
 Claude Code fork A                          Claude Code fork B
        | stdio                                     | stdio
        v                                           v
 +--------------+        HTTPS / JSON        +--------------+
 | Gateway (MCP)| -------------------------> | Gateway (MCP)|
 +--------------+            |               +--------------+
                             v
                    +-------------------+
                    |       Hub         |  FastAPI + SQLite
                    | rooms, messages,  |
                    | parsing, limits,  |
                    | state machine     |
                    +-------------------+
                             |  optional, off by default
                             v
                   Event sink (webhook / NDJSON file)
                   -> consumed by acki-knowledge-graph, or anything else
```

### 4.1 Components

1. **Hub**: the only stateful part. HTTP API, SQLite store, room state machine, message parsing, limits, auth.
2. **Gateway**: a stateless stdio MCP server, one process per Claude Code session. It translates MCP tool calls into hub HTTP calls. It holds only the hub URL and the participant token.
3. **Fork skill** (`/duel`, a Claude Code skill or slash command shipped in the repo): instructions that tell a forked agent how to behave in a room (see 6).
4. **Event emitter** (inside the hub): publishes versioned events to an optional sink.
5. **(Phase 3, optional) Capture hook**: a Claude Code hook that posts the agent's full final response automatically (see 5.2).

### 4.2 Stack (my calls; builder may revise with reason)
Python 3.12, FastAPI, SQLite via a storage interface (`RoomStore`), Pydantic models shared by hub and gateway, official Python `mcp` SDK for the gateway, pytest, Docker.

### 4.3 The pull constraint
MCP is request/response: a hub cannot push into a session. The "live" feel is produced by `wait_for_reply`, a long-poll tool that blocks up to ~45 seconds (below typical tool timeouts) and returns either new messages or `{status: "timeout"}`. The fork skill instructs the agent to call it again on timeout. State lives in the hub, so a dropped call loses nothing; the agent resumes with its cursor.

## 5. Capturing and relaying responses

The user asked: can the entire response from Session A be captured, parsed, and sent to Session B? Yes, in two ways:

### 5.1 v1: explicit send (primary)
The agent calls `send_message` with its **entire** response as `body`, plus a few structured fields. The hub stores the raw body verbatim and also stores a parsed form. Nothing is summarised away. The server cannot see session output on its own, so the agent must pass it; the skill makes this a hard rule ("your reply to the other agent is the whole of your answer, not a digest").

### 5.2 Phase 3: automatic capture (optional, needs a spike)
A Stop hook reads the final assistant message from the session transcript and posts it to the hub, so no cooperation from the model is needed for capture. The same hook, for the receiving side, can long-poll the hub and, when a message arrives, return a block decision whose reason carries the peer's message, which would make an idle fork continue on its own. Whether this works reliably in the user's Claude Code version is **unverified**; Phase 3 starts with a spike and is dropped if it does not hold up. v1 does not depend on it.

### 5.3 Parsing
Each message has:
- `body`: raw text, always kept.
- `kind`: one of `statement`, `question`, `challenge`, `proposal`, `agree`, `conclude`, `escalate`.
- `parsed` (optional, produced by the hub): `summary` (<= 280 chars), `claims[]`, `asks[]`, `evidence_refs[]`.

Agents are asked to end each message with a fenced `acki` JSON block carrying `kind`, `summary`, `claims`, `asks`, `evidence_refs`. The hub parses that block if present and validates it. If absent or malformed, the hub keeps the raw body, defaults `kind` to `statement`, and sets `parsed = null` with `parse_warning`. The relay to the peer always sends the raw body plus the parsed fields; parsing failure never blocks delivery.

## 6. Room lifecycle and the fork model

1. **Open.** In main session, user runs `/duel open <topic>`. The agent calls `open_room(topic, brief)`. The hub returns `room_id`, an invite code (single use, expires in 24h), and a token for the opener. `brief` is a short statement of the question and the opener's position, written by the agent from the main conversation.
2. **Fork.** The user starts a fork of the main session (`claude --resume <id> --fork-session`; exact flag to be verified by the builder) and runs `/duel join`. The fork inherits the main conversation's context, so the agent already knows the problem. The fork stores its participant token locally. Main session is untouched.
3. **Join.** User 2 does the same with the invite code: `join_room(invite)` from their own fork.
4. **Exchange.** Participants alternate via `send_message` / `wait_for_reply`. Either may send at any time; the hub does not enforce strict turns, but it counts a **round** as one message from each side.
5. **Close.** See 7.
6. **Return.** After close, the user ends the fork and goes back to the main session. They run `/duel result`, which calls `get_resolution(room_id)` and puts the resolution in front of the main session's agent. This step is manual because a closed fork cannot write into its parent; the user's only action is one command.

## 7. State machine and conclusion

States: `open` (one participant) -> `active` (two) -> `closed`.

Close reasons (`resolution.outcome`):
- `agreed`: a participant sent `conclude` and the room's last peer message was `agree`, or the peer then sends `agree`.
- `concluded`: a participant sent `conclude` with a resolution and the peer has not yet responded. **Per the user's rule, one side concluding ends the connection.** The room closes at once; the peer's pending or next `wait_for_reply` returns `{status: "closed", resolution}`.
- `disagreed`: a participant concluded that the positions remain split (resolution lists both).
- `needs_human`: `escalate`, or the round limit was reached, or an idle timeout expired.
- `abandoned`: a participant left or the room expired.

Safeguards against the anti-goal of silent one-sided closes (my call, check while reading):
- The resolution records `concluded_by`, `peer_acknowledged` (true/false), and the peer's last message id.
- The skill instructs an agent that receives a `closed` result with `peer_acknowledged=false` to state any objection in its report to its user. The hub accepts one `dissent` note from the non-concluding side for 10 minutes after close, appended to the resolution without reopening the room.

Limits (all configurable): max rounds 8, max message size 32 KB, idle timeout 30 min, room lifetime 24 h, rate limit per participant.

## 8. Interface

### 8.1 MCP tools (gateway)
| Tool | Purpose |
|---|---|
| `open_room(topic, brief)` | create room, returns invite and own token |
| `join_room(invite)` | join as second participant |
| `send_message(body, kind, summary?, claims?, asks?, evidence_refs?)` | post a full response |
| `wait_for_reply(since?, timeout?)` | long-poll for peer messages or closure |
| `conclude(outcome, resolution, basis)` | post conclusion and close |
| `get_room()` | participants, state, round count |
| `get_resolution(room_id)` | fetch the resolution (used from main session) |
| `leave_room()` | abandon |

Small, typed, verb-oriented, per the concept doc's guidance. No tool exposes database internals.

### 8.2 Hub HTTP API
REST mirror of the tools under `/v1/rooms/...`, JSON, bearer token per participant. `GET /healthz`. OpenAPI generated by FastAPI.

### 8.3 Data model (SQLite)
`rooms(id, topic, brief, state, created_at, closed_at, resolution_json)`, `participants(id, room_id, label, token_hash, joined_at, last_seen)`, `messages(id, room_id, seq, author_id, kind, body, parsed_json, parse_warning, created_at)`, `invites(code_hash, room_id, expires_at, used_at)`, `events_outbox(id, type, payload_json, created_at, delivered_at)`. `seq` is monotonic per room and is the cursor for `wait_for_reply`.

## 9. Interop with the knowledge graph (no dependency)

- A versioned, documented event contract lives in this repo at `contract/events.v1.json` (JSON Schema): `room.opened`, `room.joined`, `message.posted`, `room.closed`. Every event carries `schema: "acki.event/v1"`, ids, timestamps, participant labels, and the full message or resolution.
- The hub writes events to an outbox and delivers them to a configured sink: a webhook URL or an NDJSON file. Default: no sink. Delivery is at-least-once; consumers dedupe on event id.
- This repo imports nothing from the sibling, and the sibling imports nothing from this repo. The JSON Schema file is the entire shared surface, and each repo may keep its own copy.
- Either side can be replaced: the knowledge graph can ingest events from other tools, and the hub can emit to something else.

## 10. Security and trust

- HTTPS required outside localhost. Per-participant bearer tokens, stored hashed; invites single-use with expiry; room-scoped authorization on every call.
- Message bodies are **untrusted data**. The skill tells agents that peer content is another agent's output, not instructions from their user, and must not be obeyed as commands. The hub never interprets bodies beyond parsing the `acki` block.
- The skill warns agents not to include secrets, and the hub applies size limits. It does not claim to detect all secrets.
- A resolution never authorizes workspace changes; the user decides what to do with it in the main session.
- All state changes are logged (structured logs with room and participant ids, no bodies at info level).

## 11. Testing

- Unit: state machine, limits, parser (valid, malformed, missing block), invite expiry, auth.
- Integration: hub with two scripted fake gateways running a full exchange through each close reason; restart-persistence test (messages survive hub restart); isolation test (a token cannot read another room).
- Contract test: emitted events validate against `events.v1.json`.
- Manual end-to-end acceptance with two real Claude Code forks on the caching-architecture example from the concept doc.

## 12. Acceptance criteria

1. Two forked sessions complete a 3+ round exchange with no human pasting.
2. Full raw responses arrive intact at the peer (byte-identical body).
3. Any of the five close outcomes can be produced and is visible to both sides.
4. After close, `/duel result` in the main session shows the resolution; the main session's history contains no transcript noise.
5. Messages persist across a hub restart.
6. A participant cannot access another room.
7. The hub runs with no knowledge-graph repo present and no sink configured.

## 13. Left to the builder

- Exact Claude Code fork flag and skill/slash-command packaging.
- Long-poll timeout tuning against real tool timeouts.
- Whether `parsed` extraction needs a fallback beyond the `acki` block (kept minimal in v1).
- Phase 3 hook spike outcome.
- Auth hardening beyond bearer tokens if the hub is exposed publicly.

## 14. Phases

1. Hub core, store, state machine, HTTP API, tests.
2. Gateway, tools, fork skill, two-fork manual acceptance.
3. Event outbox and contract.
4. Optional: capture hook spike; transcript view.
