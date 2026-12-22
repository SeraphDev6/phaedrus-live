"""What the web layer hands to the voice pipeline for one call. No vendor code."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from phaedrus.config import Settings
from phaedrus.db.repo import Repo


@dataclass(frozen=True)
class CallSession:
    websocket: Any  # The accepted Twilio Media Streams socket, already past its "start" message.
    stream_sid: str
    call_sid: str
    call_id: UUID
    caller_id: UUID | None = None
    # "inbound": they phoned us. "outbound": we are calling them back.
    direction: str = "inbound"
    # The earlier call an outbound call continues.
    follows_call_id: UUID | None = None
    # True when this stream replaces one that died mid-call.
    resumed: bool = False


# Runs the conversation and returns when the call is over.
CallRunner = Callable[[CallSession, Settings, Repo], Awaitable[None]]
