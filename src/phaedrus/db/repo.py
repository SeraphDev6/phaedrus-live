"""Everything the app asks of Postgres in Phase 1."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from uuid import UUID

import asyncpg

from phaedrus.db.crypto import PhoneVault

_ENDED = ("completed", "failed", "turned_away")


@dataclass(frozen=True)
class Turn:
    seq: int
    speaker: str
    text: str
    was_interrupted: bool
    latency_ms: int | None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Repo:
    def __init__(self, pool: asyncpg.Pool, vault: PhoneVault):
        self._pool = pool
        self._vault = vault

    async def ping(self) -> None:
        await self._pool.fetchval("select 1")

    # --- callers ---

    async def upsert_caller(self, phone: str) -> UUID:
        return await self._pool.fetchval(
            "insert into callers (phone_encrypted, phone_hash) values ($1, $2) "
            "on conflict (phone_hash) do update set phone_hash = excluded.phone_hash "
            "returning id",
            self._vault.encrypt(phone),
            self._vault.hash(phone),
        )

    async def calls_in_last_day(self, caller_id: UUID) -> int:
        """Calls we actually took. Ones we turned away don't count against the caller."""
        return await self._pool.fetchval(
            "select count(*) from calls where caller_id = $1 "
            "and started_at > now() - interval '24 hours' and status <> 'turned_away'",
            caller_id,
        )

    # --- calls ---

    async def create_call(
        self,
        *,
        twilio_sid: str,
        caller_id: UUID,
        kind: str,
        direction: str,
        status: str = "ringing",
    ) -> UUID:
        """Idempotent on the Twilio call id, because Twilio retries webhooks."""
        return await self._pool.fetchval(
            "insert into calls (twilio_sid, caller_id, kind, direction, status) "
            "values ($1, $2, $3, $4, $5) "
            "on conflict (twilio_sid) do update set twilio_sid = excluded.twilio_sid "
            "returning id",
            twilio_sid,
            caller_id,
            kind,
            direction,
            status,
        )

    async def issue_stream_token(self, call_id: UUID, ttl_secs: int) -> str:
        token = secrets.token_urlsafe(32)
        await self._pool.execute(
            "update calls set stream_token_hash = $2, "
            "stream_token_expires_at = now() + make_interval(secs => $3) where id = $1",
            call_id,
            _token_hash(token),
            float(ttl_secs),
        )
        return token

    async def redeem_stream_token(self, *, call_id: UUID, twilio_sid: str, token: str) -> bool:
        """True once, for the right call, before it expires. Then never again."""
        row = await self._pool.fetchval(
            "update calls set stream_token_hash = null, stream_token_expires_at = null "
            "where id = $1 and twilio_sid = $2 and stream_token_hash = $3 "
            "and stream_token_expires_at > now() returning id",
            call_id,
            twilio_sid,
            _token_hash(token),
        )
        return row is not None

    async def begin_resume(self, twilio_sid: str) -> tuple[UUID, int] | None:
        """Count a stream reconnect. Returns the call and how many there have now been."""
        row = await self._pool.fetchrow(
            "update calls set resume_count = resume_count + 1 where twilio_sid = $1 "
            "returning id, resume_count",
            twilio_sid,
        )
        return (row["id"], row["resume_count"]) if row else None

    async def mark_in_progress(self, call_id: UUID) -> None:
        await self._pool.execute(
            "update calls set status = 'in_progress' where id = $1 and status = 'ringing'", call_id
        )

    async def mark_disclosed(self, call_id: UUID) -> None:
        await self._pool.execute(
            "update calls set disclosed_at = coalesce(disclosed_at, now()) where id = $1", call_id
        )

    async def close_call(self, twilio_sid: str, status: str) -> None:
        """Record how a call ended. The first ending recorded wins."""
        assert status in _ENDED
        await self._pool.execute(
            "update calls set status = $2, ended_at = now() "
            "where twilio_sid = $1 and ended_at is null",
            twilio_sid,
            status,
        )

    # --- turns ---

    async def add_turn(
        self,
        *,
        call_id: UUID,
        speaker: str,
        text: str,
        was_interrupted: bool = False,
        latency_ms: int | None = None,
    ) -> int:
        """Append to the transcript. Numbering continues across a stream reconnect."""
        return await self._pool.fetchval(
            "insert into turns (call_id, seq, speaker, text, was_interrupted, latency_ms) "
            "select $1, coalesce(max(seq), 0) + 1, $2, $3, $4, $5 from turns where call_id = $1 "
            "returning seq",
            call_id,
            speaker,
            text,
            was_interrupted,
            latency_ms,
        )

    async def list_turns(self, call_id: UUID) -> list[Turn]:
        rows = await self._pool.fetch(
            "select seq, speaker, text, was_interrupted, latency_ms from turns "
            "where call_id = $1 order by seq",
            call_id,
        )
        return [Turn(**dict(r)) for r in rows]
