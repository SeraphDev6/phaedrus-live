import asyncpg
import pytest

from phaedrus.db.crypto import PhoneVault
from phaedrus.db.migrate import migrate
from phaedrus.db.repo import Repo

PHONE = "+15555550100"


@pytest.fixture
async def pool(settings):
    pool = await asyncpg.create_pool(settings.database_url)
    yield pool
    await pool.close()


@pytest.fixture
def repo(pool, settings) -> Repo:
    return Repo(pool, PhoneVault(settings.phone_encryption_key, settings.phone_hash_key))


async def _call(repo: Repo, sid: str = "CA1"):
    caller_id = await repo.upsert_caller(PHONE)
    call_id = await repo.create_call(
        twilio_sid=sid, caller_id=caller_id, kind="onboarding", direction="inbound"
    )
    return caller_id, call_id


async def test_migrating_twice_does_nothing(settings):
    assert await migrate(settings.database_url) == []


async def test_a_caller_is_one_row_and_the_number_is_not_readable(repo, pool, settings):
    first = await repo.upsert_caller(PHONE)
    assert await repo.upsert_caller(PHONE) == first
    assert await repo.upsert_caller("+15555550101") != first
    row = await pool.fetchrow("select * from callers where id = $1", first)
    assert PHONE.encode() not in bytes(row["phone_encrypted"])
    assert PHONE not in row["phone_hash"]
    vault = PhoneVault(settings.phone_encryption_key, settings.phone_hash_key)
    assert vault.decrypt(row["phone_encrypted"]) == PHONE


async def test_twilio_retrying_a_webhook_does_not_make_a_second_call(repo):
    caller_id, call_id = await _call(repo)
    again = await repo.create_call(
        twilio_sid="CA1", caller_id=caller_id, kind="onboarding", direction="inbound"
    )
    assert again == call_id


async def test_stream_token_works_once_for_the_right_call(repo):
    _, call_id = await _call(repo)
    token = await repo.issue_stream_token(call_id, 60)
    assert not await repo.redeem_stream_token(call_id=call_id, twilio_sid="CA-other", token=token)
    assert not await repo.redeem_stream_token(call_id=call_id, twilio_sid="CA1", token="guess")
    assert await repo.redeem_stream_token(call_id=call_id, twilio_sid="CA1", token=token)
    assert not await repo.redeem_stream_token(call_id=call_id, twilio_sid="CA1", token=token)


async def test_stream_token_expires(repo):
    _, call_id = await _call(repo)
    token = await repo.issue_stream_token(call_id, 0)
    assert not await repo.redeem_stream_token(call_id=call_id, twilio_sid="CA1", token=token)


async def test_turns_are_numbered_in_order(repo):
    _, call_id = await _call(repo)
    await repo.add_turn(call_id=call_id, speaker="agent", text="What's your picture of it?")
    await repo.add_turn(call_id=call_id, speaker="caller", text="Prices fall.")
    await repo.add_turn(
        call_id=call_id, speaker="agent", text="Why would", was_interrupted=True, latency_ms=900
    )
    turns = await repo.list_turns(call_id)
    assert [(t.seq, t.speaker) for t in turns] == [(1, "agent"), (2, "caller"), (3, "agent")]
    assert turns[2].was_interrupted and turns[2].latency_ms == 900


async def test_first_recorded_ending_wins(repo, pool):
    await _call(repo)
    await repo.close_call("CA1", "completed")
    await repo.close_call("CA1", "failed")
    assert await pool.fetchval("select status from calls where twilio_sid = 'CA1'") == "completed"


async def test_turned_away_calls_do_not_count_against_the_caller(repo):
    caller_id, _ = await _call(repo)
    await repo.create_call(
        twilio_sid="CA2",
        caller_id=caller_id,
        kind="onboarding",
        direction="inbound",
        status="turned_away",
    )
    assert await repo.calls_in_last_day(caller_id) == 1


async def test_resume_is_counted(repo):
    _, call_id = await _call(repo)
    assert await repo.begin_resume("CA1") == (call_id, 1)
    assert await repo.begin_resume("CA1") == (call_id, 2)
    assert await repo.begin_resume("CA-unknown") is None


async def test_calls_left_open_by_a_crash_are_closed(repo):
    _, call_id = await _call(repo)
    # Too recent to be sure nobody is on it.
    assert await repo.close_abandoned_calls(60) == 0
    await repo._pool.execute("update calls set started_at = now() - interval '1 hour'")
    assert await repo.close_abandoned_calls(60) == 1
    assert (await repo.get_call(call_id)).status == "failed"
    assert await repo.close_abandoned_calls(60) == 0
