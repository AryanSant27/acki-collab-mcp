# Acceptance checklist (v2 private relay)

Automated coverage is noted; items marked MANUAL need two real Claude Code forks.

| # | Criterion (private-relay spec, section 5) | Evidence |
|---|---|---|
| 1 | A marker in topic, brief, messages and resolution never appears in plaintext in hub responses, logs or store | `tests/e2e/test_private_relay.py::test_hub_never_sees_plaintext...`, `test_memory_store_internals_hold_no_plaintext`, `tests/gateway/test_tools.py::test_hub_never_sees_plaintext` |
| 2 | Wrong key gives `undecryptable` (no exception); tampering detected | `test_wrong_key_joiner...`, `test_hub_flipping_kind_is_detected`, `test_hub_rewriting_author_is_detected`, `tests/gateway/test_crypto.py` |
| 3 | Both users' `events.ndjson` hold the same message events | `test_both_machines_hold_identical_message_events`, e2e test |
| 4 | Memory mode creates no files | `test_memory_mode_creates_no_files`, e2e `hubdir` listing |
| 5 | Hub restart mid-room gives `room_lost` and a valid local record | `test_hub_restart_loses_room_but_local_record_survives` |
| 6 | API key enforced; a key's extra room refused | `tests/hub/test_api_keys.py`, e2e `test_api_key_required_for_hosted_hub` |
| 7 | Closed room purged after the dissent window | `tests/hub/test_purge.py` |
| 8 | No dependency on the knowledge-graph repo; events validate against the contract | `tests/test_no_sibling_import.py`, `tests/gateway/test_recorder.py` |

## Manual two-fork procedure

1. Start the hub (or use the provider's), add the gateway to both users' Claude Code with their own
   `COLLAB_LABEL`, `COLLAB_STATE_FILE`, `COLLAB_SESSIONS_DIR` (and `COLLAB_API_KEY` if hosted).
2. User 1: `/duel open <topic>`, share the full invite (`<code>.<key>`) privately.
3. Each user forks (`claude --resume <id> --fork-session`) and joins; observe 3+ rounds with no pasting.
4. Check each user's `~/.collab/sessions/<room_id>/` holds `events.ndjson`, `transcript.md`, `resolution.json`.
5. End the forks; run `/duel result` in the main sessions.
