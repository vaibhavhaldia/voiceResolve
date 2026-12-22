"""Room naming, local credentials and scoped LiveKit join tokens."""

from dataclasses import dataclass, field
from datetime import timedelta
import os
import re
from typing import Literal
from urllib.parse import urlsplit

from ..contracts import Session


@dataclass(frozen=True)
class RoomScope:
    tenant_id: str
    session_id: str

    def __post_init__(self) -> None:
        for value in (self.tenant_id, self.session_id):
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value):
                raise ValueError("Tenant and session IDs must be 1-64 safe ASCII characters")

    @property
    def name(self) -> str:
        return f"vr-{len(self.tenant_id)}-{self.tenant_id}-{self.session_id}"

    @property
    def session(self) -> Session:
        return Session(self.tenant_id, self.session_id)


@dataclass(frozen=True)
class LiveSettings:
    url: str
    api_key: str = field(repr=False)
    api_secret: str = field(repr=False)

    def __post_init__(self) -> None:
        url = urlsplit(self.url)
        if (
            url.scheme != "ws"
            or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or url.username is not None or url.password is not None
            or url.port is None or url.port == 0
            or url.path not in {"", "/"} or url.query or url.fragment
        ):
            raise ValueError("LiveKit URL must be a local ws:// origin with a port")
        if not self.api_key.strip() or not self.api_secret.strip():
            raise ValueError("Set LIVEKIT_API_KEY and LIVEKIT_API_SECRET")
        host = "[::1]" if url.hostname == "::1" else "127.0.0.1"
        object.__setattr__(self, "url", f"ws://{host}:{url.port}")

    @classmethod
    def from_env(cls) -> "LiveSettings":
        return cls(
            os.environ.get("LIVEKIT_URL", "ws://127.0.0.1:7880"),
            os.environ.get("LIVEKIT_API_KEY", ""),
            os.environ.get("LIVEKIT_API_SECRET", ""),
        )


def join_token(
    settings: LiveSettings, scope: RoomScope, role: Literal["user", "worker"], ttl: int = 300,
) -> str:
    from livekit import api

    if role not in {"user", "worker"}:
        raise ValueError("Participant role must be user or worker")
    if not 1 <= ttl <= 600:
        raise ValueError("Join tokens must expire within 1-600 seconds")
    return (
        api.AccessToken(settings.api_key, settings.api_secret)
        .with_identity(role)
        .with_ttl(timedelta(seconds=ttl))
        .with_grants(api.VideoGrants(
            room_join=True, room=scope.name,
            room_create=False, room_admin=False, room_list=False, room_record=False,
            ingress_admin=False, can_publish=True, can_subscribe=True,
            can_publish_sources=["microphone"], can_publish_data=(role == "worker"),
            can_update_own_metadata=False,
        ))
        .to_jwt()
    )


async def create_room(settings: LiveSettings, scope: RoomScope) -> dict:
    from livekit import api

    async with api.LiveKitAPI(
        settings.url, settings.api_key, settings.api_secret, failover=False,
    ) as client:
        room = await client.room.create_room(api.CreateRoomRequest(
            name=scope.name, max_participants=2, empty_timeout=60, departure_timeout=15,
        ))
        return {"room": room.name, "max_participants": room.max_participants}


async def room_participants(settings: LiveSettings, scope: RoomScope) -> list[str]:
    from livekit import api

    async with api.LiveKitAPI(
        settings.url, settings.api_key, settings.api_secret, failover=False,
    ) as client:
        response = await client.room.list_participants(api.ListParticipantsRequest(room=scope.name))
        return sorted(participant.identity for participant in response.participants)


async def delete_room(settings: LiveSettings, scope: RoomScope) -> None:
    from livekit import api

    async with api.LiveKitAPI(
        settings.url, settings.api_key, settings.api_secret, failover=False,
    ) as client:
        await client.room.delete_room(api.DeleteRoomRequest(room=scope.name))
