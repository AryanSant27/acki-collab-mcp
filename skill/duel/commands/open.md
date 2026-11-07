---
description: Open a duel room for the question in this session
argument-hint: <topic>
---

Call `open_room` with `topic` = $ARGUMENTS and a `brief` you write from this conversation:
the question, your current position, and what would change your mind. Show the user the
returned `invite` code and tell them to:

1. Send the invite to the other user.
2. Start a fork of this session: `claude --resume <this-session-id> --fork-session`
3. In the fork run `/duel join`.

Do not send any messages from this main session.
