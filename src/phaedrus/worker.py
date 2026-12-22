"""The worker process: takes due jobs and places calls. `python -m phaedrus.worker`

A retried job must never ring someone twice. The `calls` row is created, keyed by
the job, before Twilio is asked to dial. If an earlier attempt got as far as
asking and we don't know what happened, we look the call up and do not redial.
"""

from __future__ import annotations

import asyncio
import signal
from uuid import UUID

import asyncpg
from loguru import logger

from phaedrus.config import Settings, get_settings
from phaedrus.core.calling import can_call_back, can_start_lesson
from phaedrus.db.crypto import PhoneVault
from phaedrus.db.jobs import Job, Jobs
from phaedrus.db.repo import Repo
from phaedrus.telephony import Dialer, TwilioDialer

PLACE_CALL = "place_call"


async def place_call(job: Job, *, repo: Repo, dialer: Dialer, settings: Settings) -> str:
    """Place one outbound call. Returns a short note on what happened."""
    caller = await repo.get_caller(UUID(job.payload["caller_id"]))
    if caller is None:
        return "skipped: caller is gone"
    if caller.opted_out or caller.paused:
        return "skipped: caller opted out or paused"
    if not await repo.has_consent(caller.id, "callback"):
        return "skipped: no consent on record"
    if not can_call_back(caller.phone):
        return "skipped: not a US or Canada number"
    if not can_start_lesson(payments_enabled=settings.payments_enabled):
        return "skipped: lesson not allowed"

    follows = job.payload.get("follows_call_id")
    call = await repo.begin_outbound_call(
        dial_key=job.idempotency_key,
        caller_id=caller.id,
        follows_call_id=UUID(follows) if follows else None,
    )
    if call.twilio_sid:
        return "already placed"

    if call.dial_started_at is not None:
        # An earlier attempt asked Twilio to dial and we never learned the answer.
        sid = await dialer.find_call(to=caller.phone, after=call.dial_started_at)
        if sid:
            await repo.set_twilio_sid(call.id, sid)
            return "already placed (found at Twilio)"
        await repo.abandon_call(call.id)
        return "abandoned: an earlier dial has an unknown outcome, not redialing"

    await repo.mark_dial_started(call.id)
    sid = await dialer.dial(to=caller.phone, call_id=call.id)
    await repo.set_twilio_sid(call.id, sid)
    return "placed"


async def run_once(jobs: Jobs, *, repo: Repo, dialer: Dialer, settings: Settings) -> bool:
    """Run one due job. Returns False if there was nothing to do."""
    job = await jobs.claim()
    if job is None:
        return False
    try:
        if job.kind != PLACE_CALL:
            raise ValueError(f"unknown job kind {job.kind!r}")
        note = await place_call(job, repo=repo, dialer=dialer, settings=settings)
        logger.info("job {} ({}): {}", job.id, job.kind, note)
        await jobs.complete(job.id, note)
    except Exception as error:
        logger.exception("job {} ({}) failed", job.id, job.kind)
        await jobs.fail(job, repr(error))
    return True


async def run(settings: Settings, stop: asyncio.Event) -> None:
    pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=4)
    try:
        repo = Repo(pool, PhoneVault(settings.phone_encryption_key, settings.phone_hash_key))
        jobs, dialer = Jobs(pool), TwilioDialer(settings)
        logger.info("worker started")
        while not stop.is_set():
            if not await run_once(jobs, repo=repo, dialer=dialer, settings=settings):
                try:
                    async with asyncio.timeout(settings.worker_poll_secs):
                        await stop.wait()
                except TimeoutError:
                    pass
    finally:
        await pool.close()


def main() -> None:
    async def start():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(get_settings(), stop)

    asyncio.run(start())


if __name__ == "__main__":
    main()
