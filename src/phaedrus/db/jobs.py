"""The job queue: a Postgres table and `FOR UPDATE SKIP LOCKED`. No separate queue to run."""

from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import UUID

import asyncpg

MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    payload: dict
    attempts: int
    idempotency_key: str


class Jobs:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def enqueue(
        self, kind: str, payload: dict, *, delay_secs: float, idempotency_key: str
    ) -> bool:
        """Queue a job. Returns False if one with this key already exists."""
        row = await self._pool.fetchval(
            "insert into jobs (kind, payload, run_at, idempotency_key) "
            "values ($1, $2::jsonb, now() + make_interval(secs => $3), $4) "
            "on conflict (idempotency_key) do nothing returning id",
            kind,
            json.dumps(payload),
            float(delay_secs),
            idempotency_key,
        )
        return row is not None

    async def claim(self, *, lease_secs: float = 60.0) -> Job | None:
        """Take the next due job, if any. Two workers never get the same one."""
        row = await self._pool.fetchrow(
            "update jobs set locked_until = now() + make_interval(secs => $1), "
            "attempts = attempts + 1 "
            "where id = (select id from jobs where done_at is null and run_at <= now() "
            "and (locked_until is null or locked_until < now()) "
            "order by run_at for update skip locked limit 1) "
            "returning id, kind, payload, attempts, idempotency_key",
            float(lease_secs),
        )
        if row is None:
            return None
        return Job(
            id=row["id"],
            kind=row["kind"],
            payload=json.loads(row["payload"]),
            attempts=row["attempts"],
            idempotency_key=row["idempotency_key"],
        )

    async def complete(self, job_id: int, note: str | None = None) -> None:
        await self._pool.execute(
            "update jobs set done_at = now(), locked_until = null, last_error = $2 where id = $1",
            job_id,
            note,
        )

    async def fail(
        self,
        job: Job,
        error: str,
        *,
        retry_in_secs: float = 30.0,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        """Try again later, or give up after `max_attempts`."""
        if job.attempts >= max_attempts:
            await self.complete(job.id, f"gave up: {error}")
            return
        await self._pool.execute(
            "update jobs set locked_until = null, last_error = $2, "
            "run_at = now() + make_interval(secs => $3) where id = $1",
            job.id,
            error,
            float(retry_in_secs),
        )

    async def cancel_for_caller(self, caller_id: UUID) -> int:
        """Cancel every job not yet done for this caller. Returns how many."""
        result = await self._pool.execute(
            "update jobs set done_at = now(), last_error = 'cancelled' "
            "where done_at is null and payload->>'caller_id' = $1",
            str(caller_id),
        )
        return int(result.split()[-1])
