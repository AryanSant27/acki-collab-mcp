# acki-collab-mcp

Let two Claude Code sessions settle a question head-to-head through a shared hub, instead of
the users pasting answers between chats. Each user works in a **fork** of their main session;
the forks exchange full responses until one concludes, and the users return to their
untouched main sessions with a written resolution.

Design: [`docs/superpowers/specs/2026-11-07-collab-hub-design.md`](docs/superpowers/specs/2026-11-07-collab-hub-design.md)
Plan: [`docs/superpowers/plans/2026-11-07-collab-hub.md`](docs/superpowers/plans/2026-11-07-collab-hub.md)

## Run the hub

```bash
docker build -t collab-hub .
docker run -p 8080:8080 -v collab-data:/data collab-hub
```

Or locally: `pip install -e .[dev] && collab-hub` (listens on `127.0.0.1:8080`).
Put the hub behind HTTPS for anything other than localhost; tokens are bearer secrets.

| Env var | Default | Meaning |
|---|---|---|
| `COLLAB_DB_PATH` | `collab.db` | SQLite file |
| `COLLAB_HOST` / `COLLAB_PORT` | `127.0.0.1` / `8080` | bind address |
| `COLLAB_MAX_ROUNDS` | 8 | rounds before auto-escalation |
| `COLLAB_MAX_BODY_BYTES` | 32768 | max message size |
| `COLLAB_IDLE_TIMEOUT_S` / `COLLAB_ROOM_TTL_S` | 1800 / 86400 | idle / lifetime limits |
| `COLLAB_EVENT_SINK` | unset | `file:///path/events.ndjson` or an `https://` webhook |

## Connect a Claude Code session

Each user adds the gateway (stdio MCP server) pointing at the shared hub:

```bash
claude mcp add collab -e COLLAB_HUB_URL=https://your-hub.example -e COLLAB_LABEL=alice \
  -- python -m collab_gateway
```

Install the `duel` skill by copying `skill/duel` into `~/.claude/skills/duel`
(and its `commands/*.md` into `~/.claude/commands/duel/`).

## Workflow

1. In the main session: `/duel open <topic>` -> share the invite code with the other user.
2. Fork the session: `claude --resume <session-id> --fork-session`, then `/duel join`.
3. The other user joins with `/duel join <invite>` from their own fork.
4. The agents exchange messages (`send_message` / `wait_for_reply`) until one calls `conclude`.
5. End the fork; in the main session run `/duel result`.

State (room, token, cursor) is kept in `~/.collab/state.json` (override with
`COLLAB_STATE_FILE`). If both users test on one machine, give each session its own file.

## Events

The hub can publish `acki.event/v1` events (schema: [`contract/events.v1.json`](contract/events.v1.json))
to an optional sink. This is the only interface shared with other tools, such as the sibling
`acki-knowledge-graph`; neither repo depends on the other.

## Develop

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -e .[dev]
.venv/Scripts/python -m pytest
```
