# Private Relay (v2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the v1 hub into a provider-hostable zero-knowledge relay (opaque fields, memory store, purge, caps, API-key gate) and move encryption, parsing and the local session record into the gateway.

**Architecture:** The hub keeps routing logic but stores only opaque strings, in memory by default. The gateway encrypts every content field with a key that travels only inside the invite, and writes a plaintext `acki.event/v1` record per room to the user's machine for any knowledge graph to ingest.

**Tech Stack:** Existing (Python 3.12, FastAPI, httpx, Pydantic, `mcp<2`, pytest) plus `cryptography` (AES-256-GCM).

**Spec:** `docs/superpowers/specs/2026-11-07-private-relay-design.md` (amends `2026-11-07-collab-hub-design.md`)

## Global Constraints

- Cipher AES-256-GCM, random 96-bit nonce per message; key = 32 random bytes, base64url.
- Invite = `<code>.<key>`; only `<code>` is ever sent to the hub.
- Wire string = `v1.<nonce_b64url>.<ciphertext_b64url>`; encrypted fields: topic, brief, message envelope, resolution text/basis, dissent.
- Plaintext envelope JSON: `{"body", "summary", "claims", "asks", "evidence_refs"}`.
- Hub body limit applies to the ciphertext string: 49152 bytes. Caps: 1000 live rooms; 5 MB message data per room (`413 room_full`).
- Purge: closed room dropped after `dissent_window_s` (600 s). Memory mode writes no files. Single process.
- `COLLAB_STORE` = `memory` (default) | `sqlite`. `COLLAB_API_KEYS` (comma list; when set, `X-API-Key` required on open/join), `COLLAB_ROOMS_PER_KEY` default 5.
- Hub logs ids and kinds only, never content. Hub stays free of any import of the knowledge-graph repo.
- Local record dir `COLLAB_SESSIONS_DIR` (default `~/.collab/sessions/<room_id>/`) with `events.ndjson`, `transcript.md`, `resolution.json`. Event ids: messages `sha256(f"{room_id}:{seq}")`, lifecycle `sha256(f"{room_id}:{type}")`. Events validate against `contract/events.v1.json`.
- Existing v1 Global Constraints still apply except where this plan removes the parser, `parsed` fields, outbox and `COLLAB_EVENT_SINK` from the hub.

## Plan rulings against the spec (smaller than the spec says; executor may rely on these)

- **AAD** is `room_id|author_id|kind` for messages, `room_id|resolution` for resolution fields, constants `topic` / `brief` for fields encrypted before the room id exists. The spec's `client_msg_id` in AAD cannot work because the receiver never learns it; binding `kind` also stops the hub from flipping a message's kind.
- Hub `RoomView` gains `participant_map: dict[str, str]` (participant id -> label) so the gateway can label peer messages locally.

## Review Focus

1. Invite without a key part, with extra dots, or with a bad base64 key: gateway returns `invalid_invite` and sends nothing to the hub. (Task 2)
2. Hub flips a message's `kind`, or serves it under another author id: decryption fails as `undecryptable`, never accepted. (Tasks 1, 2)
3. A message polled twice, or a gateway restart that re-polls: `events.ndjson` has no duplicate events and `transcript.md` no duplicate lines. (Task 7)
4. Unicode / CRLF / near-limit plaintext round-trips exactly through encrypt, hub, decrypt and the recorder; plaintext whose ciphertext would exceed 49152 bytes is refused by the gateway with `too_large` before sending. (Tasks 2, 7)
5. Room closed and purged while the user's agent was not polling: `get_resolution` falls back to the local record or returns `room_lost`, never crashes. (Tasks 5, 7)

---

## File Structure

```
src/collab_hub/{models,config,store,memory_store,service,api,__main__}.py   # modified / new memory_store
src/collab_hub/{parser,events}.py                                             # deleted
src/collab_gateway/{crypto,recorder,client,server,__main__}.py               # crypto, recorder new
tests/hub/{test_store_contract,test_purge,test_api_keys,...}.py
tests/gateway/{test_crypto,test_recorder,test_tools}.py
tests/e2e/test_private_relay.py
skill/duel/*, README.md, docs/acceptance.md                                   # updated
```

---

### Task 1: Gateway crypto module

**Files:** Create `src/collab_gateway/crypto.py`, `tests/gateway/test_crypto.py`; Modify `pyproject.toml` (add `cryptography>=42`)

**Interfaces:**
- Produces: `new_key() -> bytes` (32 bytes); `make_invite(code: str, key: bytes) -> str`; `split_invite(invite: str) -> tuple[str, bytes]` raising `InvalidInvite`; `seal(key: bytes, plaintext: str, aad: str) -> str` (wire string); `open_wire(key: bytes, wire: str, aad: str) -> str` raising `Undecryptable`; exceptions `InvalidInvite`, `Undecryptable` (both `Exception` subclasses).

- [ ] **Step 1: Failing tests** in `test_crypto.py`: `test_roundtrip_unicode` (`"héllo 🎉 é\r\n"` seals and opens equal); `test_wire_format` (starts with `"v1."`, exactly 3 dot-separated parts); `test_nonce_unique` (same plaintext sealed twice differs); `test_wrong_key_undecryptable`; `test_wrong_aad_undecryptable` (seal with aad `"r|a|statement"`, open with `"r|a|agree"` raises); `test_tampered_ciphertext_undecryptable` (flip one byte of the decoded ciphertext); `test_invite_roundtrip` (`split_invite(make_invite("abc", k)) == ("abc", k)`); `test_invite_invalid` for `"abc"`, `"abc."`, `".key"`, `"a.b.c"`, and `"abc.!!notbase64"`, and a key whose decoded length != 32, each raising `InvalidInvite`.
- [ ] **Step 2:** Run `pytest tests/gateway/test_crypto.py -v` — expect FAIL (import error).
- [ ] **Step 3:** Implement with `cryptography.hazmat.primitives.ciphers.aead.AESGCM`, `os.urandom(12)` nonce, base64url without padding; AAD passed as UTF-8 bytes.
- [ ] **Step 4:** Run — expect PASS (8+ tests).
- [ ] **Step 5:** Commit `feat: gateway end-to-end crypto`.

### Task 2: Gateway encrypts all content fields

**Files:** Modify `src/collab_gateway/server.py`, `src/collab_gateway/client.py`, `tests/gateway/test_tools.py`

**Interfaces:**
- Consumes: Task 1 crypto; hub endpoints unchanged (content fields are already plain strings).
- Produces: `GatewayState` additionally stores `key` (base64url) and `participant_id`. `open_room(topic, brief)` returns `{"room_id", "invite"}` where `invite = make_invite(hub_code, key)`; topic and brief are sealed with AAD `topic` / `brief` before sending. `join_room(invite)` splits the invite, sends only the code, decrypts and returns `topic`, `brief`. `send_message(body, kind, summary, claims, asks, evidence_refs)` sends `seal(key, json_envelope, f"{room_id}|{participant_id}|{kind}")`. `wait_for_reply` decrypts each peer message using AAD `f"{room_id}|{m['author_id']}|{m['kind']}"` and returns messages shaped `{"id","seq","kind","author_id","body","summary","claims","asks","evidence_refs"}` or, on failure, `{"id","seq","kind","author_id","body": None,"error":"undecryptable"}`. `conclude` seals `resolution` and `basis` with AAD `f"{room_id}|resolution"`; `get_resolution` and the `closed` wait result decrypt `text`/`basis` and add `concluded_by_label` passthrough. Client errors: a 404 on a room-scoped call returns `{"error": "room_lost"}`. Gateway pre-checks sealed length and returns `{"error": "too_large"}` if the wire string exceeds 49152 bytes.

- [ ] **Step 1: Failing tests** (update `test_tools.py`; hub still the v1 app): `test_hub_never_sees_plaintext` — after open/send/conclude with marker `"MARKER-7f3"` in topic, brief, body and resolution, scan `hub.store` rows (all messages, rooms) and assert the marker is absent; `test_peer_decrypts_exact_body` (non-ASCII + CRLF, structured fields returned); `test_invite_has_key_part` (`"." in invite`; hub invite code alone, sent to a second gateway, gives `invalid_invite` without any hub call — assert via a counting `MockTransport`); **(Review Focus 1)** parametrized invalid invites return `{"error":"invalid_invite"}` with zero hub requests; **(Review Focus 2)** a test that modifies the stored `kind` of a message in the hub store (`UPDATE messages SET kind='agree'`) makes the receiver return `error: "undecryptable"`, and one that rewrites `author_id` does too; wrong-key gateway (joiner given a different key) gets `undecryptable` per message and no exception; **(Review Focus 4)** plaintext producing a wire string over 49152 bytes returns `{"error":"too_large"}` and sends nothing; `test_room_lost` (hub restarted with fresh store -> 404 mapped to `room_lost`).
- [ ] **Step 2:** Run `pytest tests/gateway/test_tools.py -v` — expect FAIL.
- [ ] **Step 3:** Implement in `server.py` (all crypto at the gateway boundary; `client.py` unchanged apart from mapping 404 -> `HubHTTPError` already present, handle `room_lost` in `_guard` for room-scoped tools only). Remove the appended-`acki`-block logic; structured fields now live inside the sealed envelope.
- [ ] **Step 4:** Run `pytest tests -q` — expect all PASS (hub unchanged, still green).
- [ ] **Step 5:** Commit `feat: gateway encrypts topic, brief, messages, resolution`.

### Task 3: Hub opaque fields — remove parser, parsed fields, outbox

**Files:** Delete `src/collab_hub/parser.py`, `src/collab_hub/events.py`, `tests/hub/test_parser.py`, `tests/hub/test_events.py`; Modify `models.py`, `config.py`, `store.py`, `service.py`, `api.py`, `tests/hub/*`

**Interfaces:**
- Produces: `Message` loses `parsed`, `parse_warning`; `ParsedBlock` removed; `Settings.max_body_bytes = 49152`, `event_sink` removed; `SqliteRoomStore` drops the `parsed_json`, `parse_warning` columns and all outbox methods (`append_outbox`, `pending_outbox`, `mark_delivered`) and the `events_outbox` table; `RoomService` has no `_emit`; the escalate/round-limit logic uses the API-provided `kind` only. `RoomView` gains `participant_map: dict[str, str]`. API: delivery task removed.

- [ ] **Step 1: Failing tests:** edit `test_service_messages.py` — delete `test_parsed_block_and_malformed`; change size boundary to 49152 / 49153 and the multibyte case accordingly; add `test_kind_taken_from_api_only` (body containing a fenced `acki` block with `kind: "escalate"` sent as `statement` stays `statement` and does not close the room); edit `test_api.py` oversize case to 49153; add `test_room_view_participant_map` (map has both participant ids -> `alice`/`bob`); add `test_no_content_in_logs` is already covered by `test_logs_exclude_bodies` (keep).
- [ ] **Step 2:** Run `pytest tests/hub -q` — expect FAIL on the new/changed tests.
- [ ] **Step 3:** Remove the listed files and code paths; add `participant_map` to `RoomView` in `service.get_room`.
- [ ] **Step 4:** Run `pytest tests -q` — expect all PASS.
- [ ] **Step 5:** Commit `refactor: hub treats content as opaque; remove parser and outbox`.

### Task 4: Memory store and store selection

**Files:** Create `src/collab_hub/memory_store.py`, `tests/hub/test_store_contract.py`; Modify `config.py`, `api.py`, `__main__.py`, `tests/hub/conftest.py`, `tests/hub/test_api.py`

**Interfaces:**
- Produces: `MemoryRoomStore()` implementing every `RoomStore` method with the same semantics (atomic `seq`, `client_msg_id` dedupe, `consume_invite` single-use/expiry, `close_room` compare-and-set), plus new Protocol methods on **both** stores: `delete_room(room_id) -> None` (removes room, participants, messages, invites), `room_message_bytes(room_id) -> int`, `count_live_rooms() -> int`. `Settings.store: Literal["memory","sqlite"] = "memory"`; `make_store(settings) -> RoomStore` in `store.py`; `create_app` and `RoomService` fixtures use it.

- [ ] **Step 1: Failing tests:** `test_store_contract.py` runs the whole behavior set of `tests/hub/test_store.py` (seq per room, dedupe, invite, close CAS, dissent, participants/counts, delete_room, room_message_bytes) parametrized over `SqliteRoomStore(tmp)` and `MemoryRoomStore()`; **persistence test stays sqlite-only**; `test_memory_mode_creates_no_files` — with `make_store(Settings(store="memory", db_path=str(tmp_path/"x.db")))`, exchange messages through a service and assert `list(tmp_path.iterdir()) == []`. Update `conftest.make_service` to use `store="memory"` by default with a `store` override; `test_api.py::test_restart_persistence` passes `store="sqlite"`.
- [ ] **Step 2:** Run — expect FAIL.
- [ ] **Step 3:** Implement `MemoryRoomStore` with dicts and an `RLock`; add `delete_room`, `room_message_bytes`, `count_live_rooms` to `SqliteRoomStore`; `make_store` factory.
- [ ] **Step 4:** Run `pytest tests -q` — expect PASS.
- [ ] **Step 5:** Commit `feat: memory room store (default) with sqlite option`.

### Task 5: Purge and caps

**Files:** Modify `service.py`, `config.py`; Create `tests/hub/test_purge.py`

**Interfaces:**
- Produces: `Settings.max_rooms = 1000`, `Settings.max_room_bytes = 5_000_000`. `RoomService.sweep` additionally deletes (via `store.delete_room`) every closed room whose `closed_at` is older than `dissent_window_s`, and counts them in its return value only for newly closed rooms (purges returned separately as `sweep_purged` attribute `self.last_purged: int`). `open_room` raises `HubError(503, "hub_full")` when `count_live_rooms() >= max_rooms`; `send_message` raises `HubError(413, "room_full")` when stored bytes plus the new body exceed `max_room_bytes`. After purge, any room-scoped call returns the standard 404 `not_found`.

- [ ] **Step 1: Failing tests:** closed room is still readable (resolution) inside the dissent window and gone after `dissent_window_s + 1` plus `sweep` (`store.get_room(rid) is None`, participant token now yields 404 `not_found`); **(Review Focus 5)** `wait_for_reply` after purge raises 404 (not hang, not crash); undelivered messages in an open room survive a sweep; `open_room` with `max_rooms=2` refuses the third with 503 `hub_full`; closed-and-purged rooms free capacity; `send_message` beyond `max_room_bytes=100` raises 413 `room_full`.
- [ ] **Step 2:** Run — expect FAIL.
- [ ] **Step 3:** Implement in `sweep` and the two guard points; the API sweeper already calls `sweep` every 60 s (lower to 30 s).
- [ ] **Step 4:** Run `pytest tests -q` — expect PASS.
- [ ] **Step 5:** Commit `feat: purge closed rooms and enforce memory caps`.

### Task 6: API-key gate and per-key quota

**Files:** Modify `config.py`, `service.py`, `api.py`, `src/collab_gateway/client.py`, `src/collab_gateway/__main__.py`; Create `tests/hub/test_api_keys.py`

**Interfaces:**
- Produces: `Settings.api_keys: str | None` (comma list), `Settings.rooms_per_key: int = 5`. `RoomService.open_room(topic, brief, label, api_key_id: str | None = None)` records `room -> api_key_id` in memory; `api_key_id = sha256(key)[:16]`. API: when `api_keys` is set, `POST /v1/rooms` and `POST /v1/rooms/join` require `X-API-Key` in the list, else 401 `{"error":"unauthorized"}`; a key that already owns `rooms_per_key` live (unclosed) rooms gets 429 `quota_exceeded` on open. Gateway: `HubClient(base_url, transport=None, api_key=None)` sends `X-API-Key` on open/join; env `COLLAB_API_KEY`.

- [ ] **Step 1: Failing tests:** no keys configured -> open works without header; keys configured -> missing/invalid header 401 on open and join; valid header ok; with `rooms_per_key=2` the third open by the same key is 429 and a different key still succeeds; closing a room frees the slot; the API key value never appears in logs (`caplog`); gateway `HubClient` sends the header (assert via `MockTransport`).
- [ ] **Step 2:** Run — expect FAIL.
- [ ] **Step 3:** Implement with a FastAPI header dependency that reads `X-API-Key`; keep key ids only in memory.
- [ ] **Step 4:** Run `pytest tests -q` — expect PASS.
- [ ] **Step 5:** Commit `feat: api-key gate and per-key room quota`.

### Task 7: Gateway local session recorder

**Files:** Create `src/collab_gateway/recorder.py`, `tests/gateway/test_recorder.py`; Modify `src/collab_gateway/server.py`

**Interfaces:**
- Produces: `class SessionRecorder(root: Path, room_id: str)` with `record_opened(topic: str, brief: str, actor: str) -> None`, `record_joined(actor: str) -> None`, `record_message(seq: int, author_label: str, kind: str, body: str, summary: str | None, claims: list[str], asks: list[str], evidence_refs: list[str], occurred_at: str) -> None`, `record_closed(resolution: dict, occurred_at: str) -> None`, `record_lost() -> None`, `read_resolution() -> dict | None`. Files: `events.ndjson` (one `acki.event/v1` event per line, `ensure_ascii=False`, ids per Global Constraints), `transcript.md` (rewritten from events after each append), `resolution.json`. Idempotent: on init, load existing event ids; a duplicate id is skipped. Gateway wiring: own messages recorded after a successful send (seq from hub response); peer messages recorded in `wait_for_reply` after decrypt (undecryptable messages recorded with `body` = `"[undecryptable]"` and kind preserved); `closed` result and `conclude` call `record_closed`; hub 404 on a room-scoped call calls `record_lost`; `get_resolution` reads `read_resolution()` first, then the hub. Peer labels from `get_room().participant_map` (cached in state). Env `COLLAB_SESSIONS_DIR`.

- [ ] **Step 1: Failing tests:** `test_events_validate_against_contract` (every written line validates against `contract/events.v1.json` via `jsonschema`); `test_deterministic_ids` (same room/seq -> same id across two recorder instances); **(Review Focus 3)** recording the same message twice and re-instantiating the recorder then recording again leaves one event and one transcript line; `test_unicode_crlf_exact` (body with emoji, combining chars and `\r\n` round-trips from `events.ndjson` byte-exact); `test_transcript_lists_messages_in_seq_order`; `test_record_lost_noted_in_transcript`; `test_read_resolution_after_close`; gateway-level: **(Review Focus 5)** after a conclude, `get_resolution` still works when the hub has been replaced by an empty one (local-first), and returns `room_lost` only when no local resolution exists; two gateways' `events.ndjson` contain identical `message.posted` ids/bodies/order after a full exchange.
- [ ] **Step 2:** Run — expect FAIL.
- [ ] **Step 3:** Implement the recorder (append with `open(..., "a", encoding="utf-8", newline="\n")`, no locks needed beyond one process per state dir) and wire it into `GatewayTools`.
- [ ] **Step 4:** Run `pytest tests -q` — expect PASS.
- [ ] **Step 5:** Commit `feat: gateway local session recorder`.

### Task 8: Skill, end-to-end, docs

**Files:** Modify `skill/duel/SKILL.md`, `skill/duel/commands/result.md`, `README.md`, `docs/acceptance.md`, `tests/test_skill_files.py`; Create `tests/e2e/test_private_relay.py`

- [ ] **Step 1: Failing tests:** skill test additionally asserts the substrings `"sessions directory"`, `"encrypted"`, `"undecryptable"`, `"room_lost"`; e2e (`tests/e2e/test_private_relay.py`, real hub subprocess with `COLLAB_STORE=memory`, two real gateway subprocesses with separate `COLLAB_STATE_FILE` and `COLLAB_SESSIONS_DIR`, hub stdout/stderr captured to a file): (a) marker `"MARKER-9c1"` in topic, brief, 3 messages and the resolution never appears in the hub log file, in any raw HTTP response body fetched with the participant token (`GET messages`, `GET room`, `GET resolution`), or in memory store content (hub also run in-process variant asserting `MemoryRoomStore` internals); (b) both sessions dirs hold identical `message.posted` events and a `resolution.json`; (c) hub killed and restarted mid-room -> gateway returns `room_lost`, transcript notes it, earlier messages still in `events.ndjson`; (d) memory mode left no `.db` file in the hub's working dir; (e) with `COLLAB_API_KEYS=k1`, a gateway without `COLLAB_API_KEY` gets `unauthorized` on `open_room` and one with it succeeds.
- [ ] **Step 2:** Run `pytest tests/test_skill_files.py tests/e2e -q` — expect FAIL.
- [ ] **Step 3:** Update the skill text (structured args now live in the encrypted envelope; sessions saved under the sessions directory for knowledge graphs; handling of `undecryptable` and `room_lost`; `/duel result` reads the local record) and README (hosting guide: single instance, `COLLAB_STORE`, `COLLAB_API_KEYS`, `COLLAB_ROOMS_PER_KEY`; gateway env `COLLAB_API_KEY`, `COLLAB_SESSIONS_DIR`; privacy model and what the hub can see, from spec 4.4). Update `docs/acceptance.md` with the v2 criteria and their evidence.
- [ ] **Step 4:** Run `pytest -q` — expect all PASS.
- [ ] **Step 5:** Commit `feat: v2 skill, e2e privacy tests and docs`.

---

## Self-Review Notes

- **Spec coverage:** 4.1 hub changes -> Tasks 3, 4, 5, 6; 4.2 crypto -> 1, 2; 4.3 local record -> 7; 4.4 visible metadata -> README (8); 4.5 failure -> 2, 7, 8; acceptance 1 -> 8(a); 2 -> 1, 2; 3 -> 7, 8(b); 4 -> 4, 8(d); 5 -> 7, 8(c); 6 -> 6, 8(e); 7 -> 5; 8 -> 7 (schema validation) and the existing no-sibling-import test (still in tree: re-point it at `src/` after the events module is deleted).
- **Plan deviations from the spec:** AAD definition and `participant_map` (see rulings above); `RoomView` change is additive.
- **Type consistency:** wire strings, `Undecryptable`, `InvalidInvite`, `SessionRecorder` method names and `HubError` codes (`hub_full`, `room_full`, `quota_exceeded`, `unauthorized`) are used identically across tasks.
- **Note:** `tests/hub/test_events.py` currently holds `test_no_sibling_import`; move that single test into `tests/test_no_sibling_import.py` in Task 3 before deleting the file.
