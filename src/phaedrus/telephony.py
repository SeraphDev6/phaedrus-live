"""Placing and ending calls through Twilio's REST API."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Protocol
from uuid import UUID

from twilio.rest import Client

from phaedrus.config import Settings


class Dialer(Protocol):
    async def dial(self, *, to: str, call_id: UUID) -> str:
        """Ring `to`. Returns Twilio's id for the call."""

    async def find_call(self, *, to: str, after: datetime) -> str | None:
        """The id of a call we placed to `to` after that time, if Twilio has one."""

    async def hang_up(self, twilio_sid: str) -> None: ...


class TwilioDialer:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._made: Client | None = None

    @property
    def _client(self) -> Client:
        # Made on first use, so the app starts without Twilio credentials.
        if self._made is None:
            self._made = Client(self._settings.twilio_account_sid, self._settings.twilio_auth_token)
        return self._made

    async def dial(self, *, to: str, call_id: UUID) -> str:
        base = self._settings.public_base_url
        call = await asyncio.to_thread(
            self._client.calls.create,
            to=to,
            from_=self._settings.twilio_phone_number,
            # Our call id rides on the URL because this webhook can arrive before
            # we have stored the id Twilio gives the call.
            url=f"{base}/voice/outbound?call_id={call_id}",
            status_callback=f"{base}/voice/status",
            status_callback_event=["completed"],
            timeout=self._settings.ring_timeout_secs,
            # Checked in the background, so a person who answers hears us at once.
            # A machine is hung up on as soon as Twilio says so, with no message left.
            machine_detection="Enable",
            async_amd="true",
            async_amd_status_callback=f"{base}/voice/amd",
        )
        return call.sid

    async def find_call(self, *, to: str, after: datetime) -> str | None:
        calls = await asyncio.to_thread(
            self._client.calls.list,
            to=to,
            from_=self._settings.twilio_phone_number,
            start_time_after=after,
            limit=1,
        )
        return calls[0].sid if calls else None

    async def hang_up(self, twilio_sid: str) -> None:
        await asyncio.to_thread(self._client.calls(twilio_sid).update, status="completed")
