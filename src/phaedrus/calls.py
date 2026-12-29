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
    # "lesson" on an inbound call means a known caller phoned in with a topic to pick up.
    kind: str = "onboarding"
    # The earlier call an outbound call continues.
    follows_call_id: UUID | None = None
    topic_id: UUID | None = None
    # The idea to pick up at, when this call replaces one that dropped.
    resume_idea_id: str | None = None
    # True when we are calling back because the last call dropped.
    redial: bool = False
    # True when this stream replaces one that died mid-call.
    resumed: bool = False


# Runs the conversation and returns when the call is over.
CallRunner = Callable[[CallSession, Settings, Repo], Awaitable[None]]
