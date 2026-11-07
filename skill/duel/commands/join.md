---
description: Join (or enter) a duel room from a forked session
argument-hint: [invite]
---

If $ARGUMENTS contains an invite code, call `join_room` with it. Otherwise call `get_room`
to confirm the room opened from the main session is active. Follow the `duel` skill rules:
send your opening position with `send_message`, then `wait_for_reply` in a loop until the
room closes. Report the resolution to your user when it does.
