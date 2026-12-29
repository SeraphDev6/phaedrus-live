"""The worker process: builds lesson maps and places calls. `python -m phaedrus.worker`

A retried job must never ring someone twice. The `calls` row is created, keyed by
the job, before Twilio is asked to dial. If an earlier attempt got as far as
asking and we don't know what happened, we look the call up and do not redial.
"""

from __future__ import annotations

import asyncio
import signal
import time
from collections.abc import Awaitable, Callable
from uuid import UUID

import asyncpg
from loguru import logger

from phaedrus.config import Settings, get_settings
from phaedrus.core.calling import can_call_back, can_start_lesson
from phaedrus.core.lesson import Assessment, LessonMap, MapBuild, check_assessment, validate_map
from phaedrus.core.progress import LessonProgress
from phaedrus.db.crypto import PhoneVault
from phaedrus.db.jobs import Job, Jobs
from phaedrus.db.repo import Repo
from phaedrus.telephony import Dialer, TwilioDialer

PLACE_CALL = "place_call"
BUILD_MAP = "build_map"

# Given (topic, caller_said, full, progress), returns the build and the URLs it fetched.
MapBuilder = Callable[..., Awaitable[tuple[MapBuild, set[str]]]]


# A first turn shorter than this is small talk, not the ask.
_ASK_MIN_WORDS = 4


async def _asked_for(
    repo: Repo, call_id: UUID, title: str, *, fresh: bool, full: bool
) -> str | None:
    """What the caller asked to understand, in their words, when we can tell.

    On the first build that is the first real thing they said on the call. When
    they asked mid-lesson for a different lesson, it is the new focus.
    """
    if fresh:
        return title
    if full:
        return None
    for turn in await repo.list_turns(call_id):
        if turn.speaker == "caller" and len(turn.text.split()) >= _ASK_MIN_WORDS:
            return turn.text
    return None


async def build_lesson_map(job: Job, *, repo: Repo, builder: MapBuilder, settings: Settings) -> str:
    """Build and store a map for a topic. Returns a short note on what happened.

    The first ("starter") build reads what the caller said on the first call and
    also grades it. Later ("full") builds read only the latest call, plus the
    graded progress so far, so the work stays the same size however many calls
    there have been.
    """
    topic = await repo.get_topic(UUID(job.payload["topic_id"]))
    if topic is None:
        return "skipped: topic is gone"
    call_id = UUID(job.payload["call_id"])
    full = bool(job.payload.get("full"))
    # They asked for a different lesson. The old map and progress don't carry over.
    fresh = bool(job.payload.get("fresh"))

    progress = None
    if full:
        caller_said = await repo.caller_words(call_id)
        earlier = await repo.latest_map(topic.id)
        if earlier and not fresh:
            history = [Assessment(**a) for a in await repo.list_assessments(topic.id)]
            progress = LessonProgress(LessonMap(**earlier), history).brief()
    else:
        caller_said = topic.baseline_explanation

    budget = settings.full_map_budget_secs if full else settings.starter_map_budget_secs
    started = time.monotonic()
    async with asyncio.timeout(budget):
        build, fetched = await builder(
            topic=topic.title,
            caller_said=caller_said,
            full=full,
            progress=progress,
            asked_for=await _asked_for(repo, call_id, topic.title, fresh=fresh, full=full),
        )
    lesson_map = validate_map(build.map, fetched)
    version = await repo.save_map(
        topic_id=topic.id,
        lesson_map=lesson_map.model_dump(mode="json"),
        build_seconds=time.monotonic() - started,
    )

    kept = 0
    if not full:
        # Later calls are graded live, turn by turn. Only the first call needs this.
        for assessment in build.baseline:
            checked = check_assessment(assessment, lesson_map, caller_said)
            if checked:
                await repo.add_assessment(
                    topic_id=topic.id, call_id=call_id, assessment=checked.model_dump(mode="json")
                )
                kept += 1
    return f"map v{version}: {len(lesson_map.ideas)} ideas, {kept} of their statements kept"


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
    if await repo.spent_today_usd() >= settings.daily_spend_cap_usd:
        logger.critical("daily spend cap of ${} reached; not calling", settings.daily_spend_cap_usd)
        return "skipped: daily spend cap reached"

    follows, topic = job.payload.get("follows_call_id"), job.payload.get("topic_id")
    call = await repo.begin_outbound_call(
        dial_key=job.idempotency_key,
        caller_id=caller.id,
        follows_call_id=UUID(follows) if follows else None,
        topic_id=UUID(topic) if topic else None,
        resume_idea_id=job.payload.get("resume_idea_id"),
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


async def run_once(
    jobs: Jobs, *, repo: Repo, dialer: Dialer, settings: Settings, builder: MapBuilder | None = None
) -> bool:
    """Run one due job. Returns False if there was nothing to do."""
    job = await jobs.claim(
        lease_secs=max(settings.starter_map_budget_secs, settings.full_map_budget_secs) + 30
    )
    if job is None:
        return False
    try:
        if job.kind == PLACE_CALL:
            note = await place_call(job, repo=repo, dialer=dialer, settings=settings)
        elif job.kind == BUILD_MAP and builder is not None:
            note = await build_lesson_map(job, repo=repo, builder=builder, settings=settings)
        else:
            raise ValueError(f"no handler for job kind {job.kind!r}")
        logger.info("job {} ({}): {}", job.id, job.kind, note)
        await jobs.complete(job.id, note)
    except Exception as error:
        logger.exception("job {} ({}) failed", job.id, job.kind)
        if job.kind == BUILD_MAP:
            # Two tries, back to back. If both fail the callback still happens, and
            # continues from the first conversation without a map.
            await jobs.fail(job, repr(error), retry_in_secs=0, max_attempts=2)
        else:
            await jobs.fail(job, repr(error))
    return True


async def run(settings: Settings, stop: asyncio.Event) -> None:
    from phaedrus import mapbuilder

    pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=4)
    try:
        repo = Repo(pool, PhoneVault(settings.phone_encryption_key, settings.phone_hash_key))
        jobs, dialer = Jobs(pool), TwilioDialer(settings)
        agent = mapbuilder.build_map_agent(mapbuilder.builder_model(settings))

        async def builder(**request):
            return await mapbuilder.build_map(agent, **request)

        async def work() -> None:
            while not stop.is_set():
                ran = await run_once(
                    jobs, repo=repo, dialer=dialer, settings=settings, builder=builder
                )
                if not ran:
                    try:
                        async with asyncio.timeout(settings.worker_poll_secs):
                            await stop.wait()
                    except TimeoutError:
                        pass

        logger.info("worker started")
        # Two loops, so a map being built never delays a call that is due.
        await asyncio.gather(work(), work())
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
