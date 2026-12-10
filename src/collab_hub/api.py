import asyncio
import hashlib
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .config import Settings
from .models import Kind, Participant
from .ratelimit import IpLimiter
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
    limiter = IpLimiter(settings.ip_rate_limit_per_min, settings.ip_failures_per_min)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async def sweeper():
            while True:
                await asyncio.sleep(30)
                try:
                    await svc.sweep(svc.clock())
                    limiter.prune()
                except Exception:  # keep the loop alive
                    log.exception("sweep failed")
        tasks = [asyncio.create_task(sweeper())]
        yield
        for t in tasks:
            t.cancel()

    app = FastAPI(title="Collab Hub", lifespan=lifespan)
    app.state.service = svc

    def client_ip(request: Request) -> str:
        if settings.client_ip_header:
            forwarded = request.headers.get(settings.client_ip_header)
            if forwarded:
                return forwarded
        return request.client.host if request.client else "unknown"

    @app.middleware("http")
    async def limit_by_ip(request: Request, call_next):
        if request.url.path != "/healthz" and not limiter.allow(client_ip(request)):
            return JSONResponse({"error": "rate_limited"}, status_code=429)
        return await call_next(request)

    @app.exception_handler(HubError)
    async def hub_error(request: Request, e: HubError):
        if e.status == 401 or e.code == "not_found":  # a wrong key, invite or token
            limiter.fail(client_ip(request))
        return JSONResponse({"error": e.code}, status_code=e.status)

    def participant(room_id: str, authorization: str | None = Header(default=None)) -> Participant:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HubError(401, "unauthorized")
        return svc.authenticate(authorization[7:].strip(), room_id)

    allowed_keys = {k.strip() for k in (settings.api_keys or "").split(",") if k.strip()}

    def api_key_id(x_api_key: str | None = Header(default=None)) -> str | None:
        if not allowed_keys:
            return None
        given = (x_api_key or "").encode("utf-8")
        # compare against every key, so the time taken says nothing about which one nearly matched
        matches = [hmac.compare_digest(given, k.encode("utf-8")) for k in allowed_keys]
        if not any(matches):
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
        out = await svc.join_room(req.invite, req.label, key_id)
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
