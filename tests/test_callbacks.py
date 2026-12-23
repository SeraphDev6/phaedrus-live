"""Phase 2: ask for a callback, hang up, and the phone rings once."""

import asyncpg
import pytest

from phaedrus.calls import CallSession
from phaedrus.core.calling import can_call_back
from phaedrus.db.crypto import PhoneVault
from phaedrus.db.jobs import MAX_ATTEMPTS, Jobs
from phaedrus.db.repo import Repo
from phaedrus.voice.tools import CallActions
from phaedrus.worker import run_once

PHONE = "+12125550100"


class FakeDialer:
    def __init__(self):
        self.dialed: list[str] = []
        self.hung_up: list[str] = []
        self.fail_after_dialing = False
        self.fail_before_dialing = False
        self.known_to_twilio: str | None = None

    async def dial(self, *, to, call_id):
        if self.fail_before_dialing:
            raise ConnectionError("could not reach Twilio")
        self.dialed.append(to)
        if self.fail_after_dialing:
            self.known_to_twilio = "CAout1"
            raise TimeoutError("no response from Twilio")
        return f"CAout{len(self.dialed)}"

    async def find_call(self, *, to, after):
        return self.known_to_twilio

    async def hang_up(self, twilio_sid):
        self.hung_up.append(twilio_sid)


@pytest.fixture
async def pool(settings):
    pool = await asyncpg.create_pool(settings.database_url)
    yield pool
    await pool.close()


@pytest.fixture
def repo(pool, settings):
    return Repo(pool, PhoneVault(settings.phone_encryption_key, settings.phone_hash_key))


@pytest.fixture
def jobs(pool):
    return Jobs(pool)


@pytest.fixture
def dialer():
    return FakeDialer()


async def onboarding_call(repo, phone=PHONE) -> CallSession:
    caller_id = await repo.upsert_caller(phone)
    call_id = await repo.create_call(
        twilio_sid="CAin1", caller_id=caller_id, kind="onboarding", direction="inbound"
    )
    return CallSession(
        websocket=None, stream_sid="MZ1", call_sid="CAin1", call_id=call_id, caller_id=caller_id
    )


def actions_for(session, settings, repo, jobs, said="Yeah, call me back."):
    ended = []
    actions = CallActions(
        session=session,
        settings=settings,
        repo=repo,
        jobs=jobs,
        caller_words=lambda: [said] if said else [],
        on_call_should_end=lambda: ended.append(True),
    )
    return actions, ended


async def make_due(pool):
    await pool.execute(
        "update jobs set run_at = now() - interval '1 second', locked_until = null "
        "where kind = 'place_call'"
    )


async def work(jobs, repo, dialer, settings) -> bool:
    return await run_once(jobs, repo=repo, dialer=dialer, settings=settings)


async def set_maps_aside(pool):
    """These tests are about calls. Map building has its own."""
    await pool.execute("update jobs set done_at = now() where kind = 'build_map'")


def test_only_us_and_canada_numbers_can_be_called():
    assert can_call_back("+12125550100")
    assert can_call_back("+14165550100")
    for phone in ["+442071234567", "anonymous", "", "+1212555010", "2125550100"]:
        assert not can_call_back(phone)


# --- the queue -------------------------------------------------------------------------


async def test_a_job_is_queued_once_per_key_and_not_run_early(jobs):
    assert await jobs.enqueue("k", {"a": 1}, delay_secs=300, idempotency_key="x")
    assert not await jobs.enqueue("k", {"a": 2}, delay_secs=0, idempotency_key="x")
    assert await jobs.claim() is None


async def test_a_claimed_job_is_held_until_its_lease_runs_out(jobs, pool):
    await jobs.enqueue("k", {"a": 1}, delay_secs=0, idempotency_key="x")
    job = await jobs.claim(lease_secs=60)
    assert job.payload == {"a": 1} and job.attempts == 1
    assert await jobs.claim() is None  # Another worker gets nothing.
    # The worker holding it died. After the lease, it is picked up again.
    await pool.execute("update jobs set locked_until = now() - interval '1 second'")
    again = await jobs.claim()
    assert again.id == job.id and again.attempts == 2
    await jobs.complete(again.id)
    assert await jobs.claim() is None


async def test_a_failing_job_is_retried_then_given_up_on(jobs, pool):
    await jobs.enqueue("k", {}, delay_secs=0, idempotency_key="x")
    for attempt in range(1, MAX_ATTEMPTS + 1):
        job = await jobs.claim()
        assert job.attempts == attempt
        await jobs.fail(job, "boom", retry_in_secs=0)
    assert await jobs.claim() is None
    assert "gave up" in await pool.fetchval("select last_error from jobs")


# --- asking for a callback -------------------------------------------------------------


async def test_agreeing_stores_their_words_and_queues_one_call(settings, repo, jobs, pool):
    session = await onboarding_call(repo)
    actions, ended = actions_for(session, settings, repo, jobs, said="Sure, five minutes works.")

    result = await actions.schedule_callback(5)
    assert result["arranged"] and result["minutes_from_now"] == 5
    assert ended == [True]

    consent = await pool.fetchrow("select * from consents")
    assert consent["words"] == "Sure, five minutes works."
    assert consent["kind"] == "callback" and consent["call_id"] == session.call_id
    seconds = await pool.fetchval(
        "select extract(epoch from run_at - now()) from jobs where kind = 'place_call'"
    )
    assert 290 < seconds <= 300

    # The model asking twice doesn't mean two calls.
    await actions.schedule_callback(5)
    assert await pool.fetchval("select count(*) from jobs where kind = 'place_call'") == 1


async def test_callback_delay_is_kept_within_bounds(settings, repo, jobs, pool):
    session = await onboarding_call(repo)
    actions, _ = actions_for(session, settings, repo, jobs)
    assert (await actions.schedule_callback(600))["minutes_from_now"] == 30


async def test_no_callback_without_words_of_consent(settings, repo, jobs, pool):
    session = await onboarding_call(repo)
    actions, ended = actions_for(session, settings, repo, jobs, said="")
    assert not (await actions.schedule_callback(5))["arranged"]
    assert ended == [] and await pool.fetchval("select count(*) from jobs") == 0


# --- placing the call ------------------------------------------------------------------


async def requested(settings, repo, jobs, pool) -> CallSession:
    session = await onboarding_call(repo)
    actions, _ = actions_for(session, settings, repo, jobs)
    await actions.schedule_callback(5)
    await set_maps_aside(pool)
    return session


async def test_the_phone_rings_once_at_the_right_time(settings, repo, jobs, pool, dialer):
    session = await requested(settings, repo, jobs, pool)

    assert not await work(jobs, repo, dialer, settings)  # Not yet.
    assert dialer.dialed == []

    await make_due(pool)
    assert await work(jobs, repo, dialer, settings)
    assert dialer.dialed == [PHONE]
    call = await pool.fetchrow("select * from calls where direction = 'outbound'")
    assert call["twilio_sid"] == "CAout1" and call["status"] == "ringing"
    assert call["follows_call_id"] == session.call_id

    assert not await work(jobs, repo, dialer, settings)  # And only once.


async def test_a_worker_that_dies_after_dialing_does_not_ring_twice(
    settings, repo, jobs, pool, dialer
):
    await requested(settings, repo, jobs, pool)
    await make_due(pool)

    # Twilio took the request, but we never saw its answer.
    dialer.fail_after_dialing = True
    await work(jobs, repo, dialer, settings)
    assert dialer.dialed == [PHONE]

    # The job is retried, by this worker or another after a restart.
    dialer.fail_after_dialing = False
    await make_due(pool)
    assert await work(jobs, repo, dialer, settings)
    assert dialer.dialed == [PHONE]
    assert await pool.fetchval("select twilio_sid from calls where direction = 'outbound'") == (
        "CAout1"
    )


async def test_an_unknown_dial_outcome_is_abandoned_not_redialed(
    settings, repo, jobs, pool, dialer
):
    await requested(settings, repo, jobs, pool)
    await make_due(pool)
    dialer.fail_after_dialing = True
    await work(jobs, repo, dialer, settings)
    dialer.fail_after_dialing = False
    dialer.known_to_twilio = None  # Twilio has no record of it either.

    await make_due(pool)
    await work(jobs, repo, dialer, settings)
    assert dialer.dialed == [PHONE]
    assert await pool.fetchval("select status from calls where direction = 'outbound'") == "failed"


async def test_a_worker_that_dies_before_dialing_still_places_the_call(
    settings, repo, jobs, pool, dialer
):
    await requested(settings, repo, jobs, pool)
    await make_due(pool)
    # Claimed, then the worker was killed before it did anything.
    assert await jobs.claim() is not None
    await make_due(pool)
    assert await work(jobs, repo, dialer, settings)
    assert dialer.dialed == [PHONE]


async def test_stop_calling_cancels_everything(settings, repo, jobs, pool, dialer):
    session = await requested(settings, repo, jobs, pool)
    actions, ended = actions_for(session, settings, repo, jobs)

    assert (await actions.stop_calling())["stopped"]
    assert ended == [True]
    assert not await repo.has_consent(session.caller_id, "callback")
    assert (await repo.get_caller(session.caller_id)).opted_out

    await make_due(pool)
    assert not await work(jobs, repo, dialer, settings)
    assert dialer.dialed == []


async def test_opting_out_after_the_job_was_claimed_still_stops_the_call(
    settings, repo, jobs, pool, dialer
):
    session = await requested(settings, repo, jobs, pool)
    await repo.opt_out(session.caller_id)  # Without cancelling the job.
    await make_due(pool)
    assert await work(jobs, repo, dialer, settings)
    assert dialer.dialed == []
    note = await pool.fetchval("select last_error from jobs where kind = 'place_call'")
    assert "skipped" in note


async def test_numbers_outside_the_us_and_canada_are_never_dialed(
    settings, repo, jobs, pool, dialer
):
    session = await onboarding_call(repo, phone="+442071234567")
    actions, _ = actions_for(session, settings, repo, jobs)
    await actions.schedule_callback(5)
    await set_maps_aside(pool)
    await make_due(pool)
    await work(jobs, repo, dialer, settings)
    assert dialer.dialed == []


async def test_delete_my_data_removes_everything_but_the_opt_out(settings, repo, jobs, pool):
    session = await requested(settings, repo, jobs, pool)
    await repo.add_turn(call_id=session.call_id, speaker="caller", text="Call me back.")
    await repo.opt_out(session.caller_id)
    stopped = []
    actions = CallActions(
        session=session,
        settings=settings,
        repo=repo,
        jobs=jobs,
        caller_words=lambda: ["Delete my data."],
        on_call_should_end=lambda: stopped.append("end"),
        on_data_deleted=lambda: stopped.append("stop saving"),
    )

    assert (await actions.delete_my_data())["deleted"]
    assert stopped == ["stop saving", "end"]
    for table in ("calls", "turns", "topics", "lesson_maps", "assessments", "consents"):
        assert await pool.fetchval(f"select count(*) from {table}") == 0, table
    assert await pool.fetchval("select count(*) from jobs where done_at is null") == 0
    # The number stays on the do-not-call record, and nothing else does.
    assert (await repo.get_caller(session.caller_id)).opted_out


def test_a_caller_we_cannot_phone_can_still_delete_their_data(settings):
    session = CallSession(websocket=None, stream_sid="MZ1", call_sid="CA1", call_id=None)
    actions = CallActions(
        session=session,
        settings=settings,
        repo=None,
        jobs=None,
        caller_words=lambda: [],
        on_call_should_end=lambda: None,
        may_call=False,
    )
    assert [t.name for t in actions.schema().standard_tools] == ["delete_my_data"]
