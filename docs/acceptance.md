# Acceptance checklist

Automated coverage is noted; items marked MANUAL need two real Claude Code forks.

| # | Criterion (spec section 12) | Evidence |
|---|---|---|
| 1 | Two forked sessions complete a 3+ round exchange with no human pasting | e2e test (scripted agents); MANUAL with real forks |
| 2 | Full raw responses arrive intact (byte-identical body) | `test_body_roundtrip_exact`, e2e test |
| 3 | All five close outcomes producible and visible to both sides | `tests/hub/test_service_close.py` |
| 4 | `/duel result` in the main session shows the resolution; main history has no transcript noise | MANUAL |
| 5 | Messages persist across a hub restart | `test_restart_persistence`, e2e test |
| 6 | A participant cannot access another room | `test_auth_failures_and_isolation` |
| 7 | Hub runs with no knowledge-graph repo and no sink | `test_no_sink_delivers_nothing_but_records`, `test_no_sibling_import` |

## Manual two-fork procedure (caching architecture example)

1. Start the hub (`docker run -p 8080:8080 collab-hub`), add the gateway to both users' Claude Code.
2. User 1, main session: ask about local in-memory caching vs Redis for a multi-replica service,
   then `/duel open caching`.
3. User 1: `claude --resume <id> --fork-session`, `/duel join`; the agent sends its position.
4. User 2 (own machine/session): `/duel join <invite>` in a fork of their session; the agent challenges.
5. Observe 3+ rounds with no pasting. Verify the agents conclude and both forks report the resolution.
6. Both users end their forks; User 1 runs `/duel result` in the main session. Confirm the
   main session history contains only the open command and the result.
7. Verify the pull constraint: if a fork is idle when the peer replies, the reply is delivered at the
   fork's next `wait_for_reply` call. Record how often agents need re-prompting (this is the risk
   that the optional Stop-hook phase would address).
