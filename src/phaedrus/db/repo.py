"""Everything the app asks of Postgres, apart from the job queue."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg

from phaedrus.db.crypto import PhoneVault

_ENDED = ("completed", "failed", "turned_away", "missed")


@dataclass(frozen=True)
class Caller:
    id: UUID
    phone: str
    opted_out: bool
    paused: bool


@dataclass(frozen=True)
class Call:
    id: UUID
    caller_id: UUID
    kind: str
    direction: str
    status: str
    twilio_sid: str | None
    follows_call_id: UUID | None
    dial_started_at: datetime | None
    topic_id: UUID | None
    resume_idea_id: str | None
    dial_key: str | None


@dataclass(frozen=True)
class Topic:
    id: UUID
    caller_id: UUID
    title: str
    baseline_explanation: str


_CALL = (
    "id, caller_id, kind, direction, status, twilio_sid, follows_call_id, dial_started_at, "
    "topic_id, resume_idea_id, dial_key"
)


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

    @property
    def pool(self) -> asyncpg.Pool:
        return self._pool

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

    async def get_caller(self, caller_id: UUID) -> Caller | None:
        row = await self._pool.fetchrow(
            "select id, phone_encrypted, opted_out_at, paused_at from callers where id = $1",
            caller_id,
        )
        if row is None:
            return None
        return Caller(
            id=row["id"],
            phone=self._vault.decrypt(row["phone_encrypted"]),
            opted_out=row["opted_out_at"] is not None,
            paused=row["paused_at"] is not None,
        )

    async def opt_out(self, caller_id: UUID) -> None:
        """ "Stop calling me." Kept for good, so we never call this number again."""
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "update callers set opted_out_at = coalesce(opted_out_at, now()) where id = $1",
                caller_id,
            )
            await conn.execute(
                "update consents set revoked_at = now() "
                "where caller_id = $1 and revoked_at is null",
                caller_id,
            )

    # --- consent ---

    async def record_consent(
        self, *, caller_id: UUID, kind: str, words: str, call_id: UUID
    ) -> None:
        await self._pool.execute(
            "insert into consents (caller_id, kind, words, call_id) values ($1, $2, $3, $4)",
            caller_id,
            kind,
            words,
            call_id,
        )

    async def has_consent(self, caller_id: UUID, kind: str) -> bool:
        return await self._pool.fetchval(
            "select exists (select 1 from consents "
            "where caller_id = $1 and kind = $2 and revoked_at is null)",
            caller_id,
            kind,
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
        topic_id: UUID | None = None,
    ) -> UUID:
        """Idempotent on the Twilio call id, because Twilio retries webhooks."""
        return await self._pool.fetchval(
            "insert into calls (twilio_sid, caller_id, kind, direction, status, topic_id) "
            "values ($1, $2, $3, $4, $5, $6) "
            "on conflict (twilio_sid) do update set twilio_sid = excluded.twilio_sid "
            "returning id",
            twilio_sid,
            caller_id,
            kind,
            direction,
            status,
            topic_id,
        )

    async def start_over(self, call_id: UUID) -> None:
        """A caller who phoned in chose a new topic over the one we offered to pick up."""
        await self._pool.execute(
            "update calls set kind = 'onboarding', topic_id = null where id = $1", call_id
        )

    async def get_call(self, call_id: UUID) -> Call | None:
        row = await self._pool.fetchrow(f"select {_CALL} from calls where id = $1", call_id)
        return Call(**dict(row)) if row else None

    async def begin_outbound_call(
        self,
        *,
        dial_key: str,
        caller_id: UUID,
        follows_call_id: UUID | None,
        topic_id: UUID | None = None,
        resume_idea_id: str | None = None,
    ) -> Call:
        """The row for a call we are about to place. One per key, however often it is asked for."""
        row = await self._pool.fetchrow(
            "insert into calls (dial_key, caller_id, kind, direction, status, follows_call_id, "
            "topic_id, resume_idea_id) values ($1, $2, 'lesson', 'outbound', 'queued', $3, $4, $5) "
            "on conflict (dial_key) do update set dial_key = excluded.dial_key "
            f"returning {_CALL}",
            dial_key,
            caller_id,
            follows_call_id,
            topic_id,
            resume_idea_id,
        )
        return Call(**dict(row))

    async def mark_dial_started(self, call_id: UUID) -> None:
        await self._pool.execute("update calls set dial_started_at = now() where id = $1", call_id)

    async def set_twilio_sid(self, call_id: UUID, twilio_sid: str) -> None:
        await self._pool.execute(
            "update calls set twilio_sid = $2, "
            "status = case when status = 'queued' then 'ringing' else status end "
            "where id = $1 and twilio_sid is null",
            call_id,
            twilio_sid,
        )

    async def abandon_call(self, call_id: UUID) -> None:
        """A call we could not confirm was ever placed."""
        await self._pool.execute(
            "update calls set status = 'failed', ended_at = now() "
            "where id = $1 and ended_at is null",
            call_id,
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

    async def close_call(
        self, twilio_sid: str, status: str, *, answered_by: str | None = None
    ) -> None:
        """Record how a call ended. The first ending recorded wins."""
        assert status in _ENDED
        await self._pool.execute(
            "update calls set status = $2, ended_at = now(), "
            "answered_by = coalesce($3, answered_by) "
            "where twilio_sid = $1 and ended_at is null",
            twilio_sid,
            status,
            answered_by,
        )

    async def close_abandoned_calls(self, older_than_secs: float) -> int:
        """Mark calls that never recorded an ending, and are too old to be live, as failed."""
        closed = await self._pool.fetch(
            "update calls set status = 'failed', ended_at = now() "
            "where ended_at is null and started_at < now() - make_interval(secs => $1) "
            "returning id",
            older_than_secs,
        )
        return len(closed)

    async def close_unanswered(self, twilio_sid: str) -> None:
        """Twilio says the call never connected. For a call we placed, that is a miss."""
        await self._pool.execute(
            "update calls set ended_at = now(), "
            "status = case when direction = 'outbound' then 'missed' else 'failed' end "
            "where twilio_sid = $1 and ended_at is null",
            twilio_sid,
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

    async def caller_words(self, call_id: UUID) -> str:
        """Everything the caller said on one call, in order."""
        rows = await self._pool.fetch(
            "select text from turns where call_id = $1 and speaker = 'caller' order by seq", call_id
        )
        return " ".join(r["text"] for r in rows)

    # --- topics, maps, assessments ---

    async def create_topic(
        self, *, caller_id: UUID, title: str, baseline: str, call_id: UUID
    ) -> UUID:
        """Start a topic from the call it came up on."""
        async with self._pool.acquire() as conn, conn.transaction():
            topic_id = await conn.fetchval(
                "insert into topics (caller_id, title, baseline_explanation) "
                "values ($1, $2, $3) returning id",
                caller_id,
                title,
                baseline,
            )
            await conn.execute("update calls set topic_id = $2 where id = $1", call_id, topic_id)
        return topic_id

    async def get_topic(self, topic_id: UUID) -> Topic | None:
        row = await self._pool.fetchrow(
            "select id, caller_id, title, baseline_explanation from topics where id = $1", topic_id
        )
        return Topic(**dict(row)) if row else None

    async def set_topic_title(self, topic_id: UUID, title: str) -> None:
        """The caller asked for the lesson to be about something else."""
        await self._pool.execute("update topics set title = $2 where id = $1", topic_id, title)

    async def resumable_topic(self, caller_id: UUID) -> Topic | None:
        """The caller's newest unfinished topic that has a map to teach from."""
        row = await self._pool.fetchrow(
            "select id, caller_id, title, baseline_explanation from topics t "
            "where caller_id = $1 and status = 'active' "
            "and exists (select 1 from lesson_maps m where m.topic_id = t.id) "
            "order by created_at desc limit 1",
            caller_id,
        )
        return Topic(**dict(row)) if row else None

    async def save_map(self, *, topic_id: UUID, lesson_map: dict, build_seconds: float) -> int:
        """Store a new version of a topic's map. Returns its version number."""
        return await self._pool.fetchval(
            "insert into lesson_maps (topic_id, version, map, build_seconds) "
            "select $1, coalesce(max(version), 0) + 1, $2::jsonb, $3 from lesson_maps "
            "where topic_id = $1 returning version",
            topic_id,
            json.dumps(lesson_map),
            build_seconds,
        )

    async def latest_map(self, topic_id: UUID) -> dict | None:
        row = await self._pool.fetchval(
            "select map from lesson_maps where topic_id = $1 order by version desc limit 1",
            topic_id,
        )
        return json.loads(row) if row else None

    async def add_assessment(self, *, topic_id: UUID, call_id: UUID, assessment: dict) -> None:
        await self._pool.execute(
            "insert into assessments (topic_id, call_id, idea_id, state, evidence_quote, gap, "
            "was_told, next_idea_id) values ($1, $2, $3, $4, $5, $6, $7, $8)",
            topic_id,
            call_id,
            assessment["idea_id"],
            assessment["state"],
            assessment["evidence_quote"],
            assessment["gap"],
            assessment["was_told"],
            assessment["next_idea_id"],
        )

    async def list_assessments(self, topic_id: UUID) -> list[dict]:
        """Every assessment on a topic, across calls, oldest first."""
        rows = await self._pool.fetch(
            "select idea_id, state, evidence_quote, gap, was_told, next_idea_id "
            "from assessments where topic_id = $1 order by id",
            topic_id,
        )
        return [dict(r) for r in rows]

    async def set_resume_idea(self, call_id: UUID, idea_id: str) -> None:
        await self._pool.execute(
            "update calls set resume_idea_id = $2 where id = $1", call_id, idea_id
        )

    # --- cost ---

    async def record_cost(
        self, call_id: UUID, *, twilio: float, speech: float, model: float
    ) -> None:
        """What one stretch of a call cost, in cents. Adds up across a reconnect."""
        await self._pool.execute(
            "update calls set cost_twilio_cents = coalesce(cost_twilio_cents, 0) + $2, "
            "cost_speech_cents = coalesce(cost_speech_cents, 0) + $3, "
            "cost_model_cents = coalesce(cost_model_cents, 0) + $4 where id = $1",
            call_id,
            twilio,
            speech,
            model,
        )

    async def spent_today_usd(self) -> float:
        """What calls started today (UTC) have cost so far."""
        cents = await self._pool.fetchval(
            "select coalesce(sum(coalesce(cost_twilio_cents, 0) + coalesce(cost_speech_cents, 0) "
            "+ coalesce(cost_model_cents, 0)), 0) from calls "
            "where started_at >= date_trunc('day', now() at time zone 'utc') at time zone 'utc'"
        )
        return float(cents) / 100
