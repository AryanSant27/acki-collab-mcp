import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .config import Settings
from .models import Kind, Participant
from .service import HubError, RoomService
from .store import make_store

log = logging.getLogger("collab_hub")


class OpenReq(BaseModel):
    topic: str
    brief: str = ""
    label: str


class JoinReq(BaseModel):
    invite: str
    label: str


class SendReq(BaseModel):
    body: str
    kind: Kind = Kind.statement


class ConcludeReq(BaseModel):
    outcome: Literal["agreed", "disagreed", "needs_human"]
    resolution: str
    basis: str = ""


class DissentReq(BaseModel):
    text: str


def create_app(service: RoomService | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or (service.settings if service else Settings())
    svc = service or RoomService(make_store(settings), settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async def sweeper():
            while True:
                await asyncio.sleep(30)
                try:
                    await svc.sweep(svc.clock())
                except Exception:  # keep the loop alive
                    log.exception("sweep failed")
        tasks = [asyncio.create_task(sweeper())]
        yield
        for t in tasks:
            t.cancel()

    app = FastAPI(title="Collab Hub", lifespan=lifespan)
    app.state.service = svc

    @app.exception_handler(HubError)
    async def hub_error(_: Request, e: HubError):
        return JSONResponse({"error": e.code}, status_code=e.status)

    def participant(room_id: str, authorization: str | None = Header(default=None)) -> Participant:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HubError(401, "unauthorized")
        return svc.authenticate(authorization[7:].strip(), room_id)

    allowed_keys = {k.strip() for k in (settings.api_keys or "").split(",") if k.strip()}

    def api_key_id(x_api_key: str | None = Header(default=None)) -> str | None:
        if not allowed_keys:
            return None
        if not x_api_key or x_api_key not in allowed_keys:
            raise HubError(401, "unauthorized")
        return hashlib.sha256(x_api_key.encode("utf-8")).hexdigest()[:16]

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.post("/v1/rooms")
    async def open_room(req: OpenReq, key_id: str | None = Depends(api_key_id)):
        out = await svc.open_room(req.topic, req.brief, req.label, key_id)
        log.info("room opened room=%s participant=%s", out.room_id, out.participant_id)
        return out

    @app.post("/v1/rooms/join")
    async def join_room(req: JoinReq, key_id: str | None = Depends(api_key_id)):
        out = await svc.join_room(req.invite, req.label)
        log.info("room joined room=%s participant=%s", out.room_id, out.participant_id)
        return out

    @app.get("/v1/rooms/{room_id}")
    async def get_room(p: Participant = Depends(participant)):
        return svc.get_room(p)

    @app.post("/v1/rooms/{room_id}/messages")
    async def send(req: SendReq, p: Participant = Depends(participant),
                   idempotency_key: str | None = Header(default=None)):
        m = await svc.send_message(p, req.body, req.kind, client_msg_id=idempotency_key)
        log.info("message room=%s participant=%s seq=%s kind=%s", p.room_id, p.id, m.seq, m.kind.value)
        return m

    @app.get("/v1/rooms/{room_id}/messages")
    async def poll(since: int = 0, timeout: float | None = None, p: Participant = Depends(participant)):
        return await svc.wait_for_reply(p, since, timeout)

    @app.post("/v1/rooms/{room_id}/conclude")
    async def conclude(req: ConcludeReq, p: Participant = Depends(participant)):
        res = await svc.conclude(p, req.outcome, req.resolution, req.basis)
        log.info("concluded room=%s participant=%s outcome=%s", p.room_id, p.id, res.outcome.value)
        return res

    @app.post("/v1/rooms/{room_id}/dissent")
    async def dissent(req: DissentReq, p: Participant = Depends(participant)):
        return await svc.add_dissent(p, req.text)

    @app.post("/v1/rooms/{room_id}/leave")
    async def leave(p: Participant = Depends(participant)):
        return await svc.leave(p)

    @app.get("/v1/rooms/{room_id}/resolution")
    async def resolution(p: Participant = Depends(participant)):
        room = svc.store.get_room(p.room_id)
        if room.resolution is None:
            raise HubError(404, "no_resolution")
        return room.resolution

    return app
