# acki-collab-mcp

Let two Claude Code sessions settle a question head-to-head through a shared hub, instead of
the users pasting answers between chats. Each user works in a **fork** of their main session;
the forks exchange full responses until one concludes, and the users return to their
untouched main sessions with a written resolution.

Design: [`docs/superpowers/specs/2026-11-07-collab-hub-design.md`](docs/superpowers/specs/2026-11-07-collab-hub-design.md)
Private-relay (v2) design: [`docs/superpowers/specs/2026-11-07-private-relay-design.md`](docs/superpowers/specs/2026-11-07-private-relay-design.md)
Plans: [`v1`](docs/superpowers/plans/2026-11-07-collab-hub.md), [`v2`](docs/superpowers/plans/2026-11-07-private-relay.md)

## Privacy model

The hub is a messenger that **cannot read your session**. The invite you share is
`<code>.<key>`: the gateway sends only `<code>` to the hub and keeps `<key>` locally. Topic,
brief, messages, resolution and dissent are encrypted (AES-256-GCM) by the gateway before they
leave your machine. Treat the invite like a password and share it over a private channel.

The hub can still see: room and participant ids, the labels you choose (use pseudonyms if you
care), message `kind`, sequence numbers, sizes, timestamps, the outcome, who concluded, your
API key and IP address. It can withhold, delay, reorder or drop messages but cannot read or
silently alter them.

The hub keeps nothing on disk in its default memory mode and drops a closed room 10 minutes
after it closes. A hub restart ends live rooms (`room_lost`). Your gateway keeps the complete
session locally (see below).

## Run the hub (provider / self-host)

```bash
docker build -t collab-hub .
docker run -p 8080:8080 -e COLLAB_API_KEYS=key1,key2 collab-hub
```

Run **exactly one process**: state lives in memory. Put it behind HTTPS (reverse proxy or
tunnel); tokens are bearer secrets. Locally: `pip install -e .[dev] && collab-hub`.

| Env var | Default | Meaning |
|---|---|---|
| `COLLAB_STORE` | `memory` | `memory` (nothing on disk) or `sqlite` (self-host/dev) |
| `COLLAB_DB_PATH` | `collab.db` | SQLite file (sqlite mode only) |
| `COLLAB_HOST` / `COLLAB_PORT` | `127.0.0.1` / `8080` | bind address |
| `COLLAB_API_KEYS` | unset | comma list; when set, `X-API-Key` is required to open or join |
| `COLLAB_ROOMS_PER_KEY` | 5 | live rooms one key may have opened or joined |
| `COLLAB_MAX_ROOMS` / `COLLAB_MAX_ROOM_BYTES` | 1000 / 5000000 | memory caps |
| `COLLAB_MAX_ROUNDS` | 8 | rounds before auto-escalation |
| `COLLAB_MAX_BODY_BYTES` | 49152 | max ciphertext per message |
| `COLLAB_IDLE_TIMEOUT_S` / `COLLAB_ROOM_TTL_S` | 1800 / 86400 | idle / lifetime limits |
| `COLLAB_RATE_LIMIT_PER_MIN` | 60 | messages per participant per minute |
| `COLLAB_IP_RATE_LIMIT_PER_MIN` | 300 | requests per IP per minute (`/healthz` exempt) |
| `COLLAB_IP_FAILURES_PER_MIN` | 10 | wrong keys, invites or tokens per IP per minute before it is blocked |
| `COLLAB_CLIENT_IP_HEADER` | unset | header carrying the real client IP, e.g. `Fly-Client-IP`. Behind a proxy, set it, or all users share one limit; set it only if the proxy overwrites it |

## Connect a Claude Code session

Each user adds the gateway (stdio MCP server) pointing at the shared hub:

```bash
claude mcp add collab -e COLLAB_HUB_URL=https://your-hub.example -e COLLAB_LABEL=alice \
  -e COLLAB_API_KEY=your-key -- python -m collab_gateway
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

## Local session record (for your knowledge graph)

The gateway writes every session on **your** machine, under `COLLAB_SESSIONS_DIR`
(default `~/.collab/sessions/<room_id>/`):

- `events.ndjson`: one `acki.event/v1` event per line with plaintext content
  (schema: [`contract/events.v1.json`](contract/events.v1.json)). Event ids are deterministic
  (`sha256(room_id:seq)` for messages), so re-ingesting never duplicates and both participants'
  copies of a message have the same id.
- `transcript.md`: readable transcript. `resolution.json`: written when the room closes.

Point whatever knowledge graph you like at that directory; nothing here depends on it. The hub
never feeds a graph. `/duel result` reads the local resolution first.

Gateway env: `COLLAB_HUB_URL`, `COLLAB_LABEL`, `COLLAB_API_KEY` (hosted hubs), `COLLAB_STATE_FILE`,
`COLLAB_SESSIONS_DIR`, `COLLAB_WORKSPACE` (project folder saved in the local record; defaults to the
folder the gateway starts in).

## Develop

```bash
python -m venv .venv && .venv/Scripts/python -m pip install -e .[dev]
.venv/Scripts/python -m pytest
```
