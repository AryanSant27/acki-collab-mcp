from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COLLAB_")

    db_path: str = "collab.db"
    max_rounds: int = 8
    max_body_bytes: int = 49152
    idle_timeout_s: int = 1800
    room_ttl_s: int = 86400
    invite_ttl_s: int = 86400
    dissent_window_s: int = 600
    poll_timeout_s: float = 45
    rate_limit_per_min: int = 60
    ip_rate_limit_per_min: int = 300
    ip_failures_per_min: int = 10
    client_ip_header: str | None = None  # set only behind a proxy that overwrites it
    max_rooms: int = 1000
    api_keys: str | None = None
    rooms_per_key: int = 5
    max_room_bytes: int = 5_000_000
    store: Literal["memory", "sqlite"] = "memory"
    host: str = "127.0.0.1"
    port: int = 8080
