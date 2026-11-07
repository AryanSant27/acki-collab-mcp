import httpx


class HubUnreachable(Exception):
    pass


class HubHTTPError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


class HubClient:
    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None,
                 api_key: str | None = None):
        self._api_key = api_key
        self._http = httpx.AsyncClient(base_url=base_url.rstrip("/"), transport=transport,
                                       timeout=httpx.Timeout(15.0))

    async def _call(self, method: str, path: str, token: str | None = None, *,
                    json: dict | None = None, params: dict | None = None,
                    headers: dict | None = None, timeout: float | None = None):
        h = dict(headers or {})
        if token:
            h["Authorization"] = f"Bearer {token}"
        try:
            r = await self._http.request(method, path, json=json, params=params, headers=h,
                                         timeout=timeout if timeout else httpx.USE_CLIENT_DEFAULT)
        except httpx.TransportError as e:
            raise HubUnreachable(str(e)) from e
        if r.status_code >= 400:
            try:
                code = r.json().get("error", "error")
            except ValueError:
                code = "error"
            raise HubHTTPError(r.status_code, code)
        return r.json()

    def _key_headers(self) -> dict:
        return {"X-API-Key": self._api_key} if self._api_key else {}

    async def open_room(self, topic, brief, label):
        return await self._call("POST", "/v1/rooms", json={"topic": topic, "brief": brief, "label": label},
                                headers=self._key_headers())

    async def join_room(self, invite, label):
        return await self._call("POST", "/v1/rooms/join", json={"invite": invite, "label": label},
                                headers=self._key_headers())

    async def send(self, room_id, token, body, kind, idempotency_key):
        return await self._call("POST", f"/v1/rooms/{room_id}/messages", token,
                                json={"body": body, "kind": kind},
                                headers={"Idempotency-Key": idempotency_key})

    async def poll(self, room_id, token, since, timeout):
        return await self._call("GET", f"/v1/rooms/{room_id}/messages", token,
                                params={"since": since, "timeout": timeout},
                                timeout=(timeout or 45) + 10)

    async def conclude(self, room_id, token, outcome, resolution, basis):
        return await self._call("POST", f"/v1/rooms/{room_id}/conclude", token,
                                json={"outcome": outcome, "resolution": resolution, "basis": basis})

    async def room(self, room_id, token):
        return await self._call("GET", f"/v1/rooms/{room_id}", token)

    async def resolution(self, room_id, token):
        return await self._call("GET", f"/v1/rooms/{room_id}/resolution", token)

    async def leave(self, room_id, token):
        return await self._call("POST", f"/v1/rooms/{room_id}/leave", token)
