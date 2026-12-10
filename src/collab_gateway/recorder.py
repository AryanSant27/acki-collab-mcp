"""Local session record. Written on the user's own machine so any knowledge graph the user
chooses can ingest it; the hub never sees or produces any of this."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_ID = "acki.event/v1"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SessionRecorder:
    def __init__(self, root: str | Path, room_id: str):
        self.room_id = room_id
        self.dir = Path(root) / room_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.dir / "events.ndjson"
        self.transcript_path = self.dir / "transcript.md"
        self.resolution_path = self.dir / "resolution.json"
        self.lost_path = self.dir / "lost"
        self._ids: set[str] = set()
        for ev in self._read_events():
            self._ids.add(ev["id"])

    # ---- reading
    def _read_events(self) -> list[dict]:
        if not self.events_path.exists():
            return []
        with open(self.events_path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def read_resolution(self) -> dict | None:
        if not self.resolution_path.exists():
            return None
        return json.loads(self.resolution_path.read_text(encoding="utf-8"))

    # ---- writing
    def _append(self, type_: str, actor: str | None, payload: dict, occurred_at: str | None,
                event_id: str | None = None) -> bool:
        eid = event_id or _sha(f"{self.room_id}:{type_}")
        if eid in self._ids:
            return False
        event = {"schema": SCHEMA_ID, "id": eid, "type": type_, "room_id": self.room_id,
                 "occurred_at": occurred_at or _now(), "actor_label": actor, "payload": payload}
        with open(self.events_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._ids.add(eid)
        self._render_transcript()
        return True

    def record_opened(self, topic: str, brief: str, actor: str | None,
                      workspace: str | None = None) -> None:
        payload = {"topic": topic, "brief": brief}
        if workspace:
            payload["workspace"] = workspace
        self._append("room.opened", actor, payload, None)

    def record_joined(self, actor: str | None, workspace: str | None = None) -> None:
        self._append("room.joined", actor, {"workspace": workspace} if workspace else {}, None)

    def record_message(self, seq: int, author_label: str, kind: str, body: str,
                       summary: str | None, claims: list[str], asks: list[str],
                       evidence_refs: list[str], occurred_at: str) -> None:
        message = {"seq": seq, "author_label": author_label, "kind": kind, "body": body,
                   "summary": summary, "claims": claims, "asks": asks, "evidence_refs": evidence_refs}
        self._append("message.posted", author_label, {"message": message}, occurred_at,
                     event_id=_sha(f"{self.room_id}:{seq}"))

    def record_closed(self, resolution: dict, occurred_at: str | None = None) -> None:
        self.resolution_path.write_text(json.dumps(resolution, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
        self._append("room.closed", resolution.get("concluded_by_label"),
                     {"resolution": resolution}, occurred_at)
        self._render_transcript()

    def record_lost(self) -> None:
        self.lost_path.write_text("hub no longer has this room", encoding="utf-8")
        self._render_transcript()

    # ---- transcript
    def _render_transcript(self) -> None:
        events = self._read_events()
        topic = brief = None
        messages = []
        for ev in events:
            if ev["type"] == "room.opened":
                topic, brief = ev["payload"]["topic"], ev["payload"]["brief"]
            elif ev["type"] == "message.posted":
                messages.append((ev["payload"]["message"], ev["occurred_at"]))
        messages.sort(key=lambda x: x[0]["seq"])
        lines = [f"# {topic or 'duel session'}", f"Room `{self.room_id}`", ""]
        if brief:
            lines += ["## Brief", brief, ""]
        lines.append("## Messages")
        for m, at in messages:
            lines += ["", f"### [{m['seq']}] {m['author_label']} ({m['kind']}) - {at}", "", m["body"]]
            if m.get("summary"):
                lines += ["", f"_Summary:_ {m['summary']}"]
        res = self.read_resolution()
        if res:
            lines += ["", "## Resolution", f"**{res.get('outcome')}** - {res.get('text', '')}",
                      "", f"Basis: {res.get('basis', '')}"]
        if self.lost_path.exists():
            lines += ["", "> Room lost: the hub no longer has this room. "
                          "Everything above was recorded before it was lost."]
        self.transcript_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
