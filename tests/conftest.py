import asyncio
import os

import asyncpg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from phaedrus.config import Settings
from phaedrus.db.migrate import migrate
from phaedrus.web.app import create_app

# Tests that touch Postgres need a database they are allowed to wipe.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")


async def _reset(url: str) -> None:
    conn = await asyncpg.connect(url)
    try:
        await conn.execute("drop schema public cascade; create schema public")
    finally:
        await conn.close()
    await migrate(url)


@pytest.fixture
def database_url() -> str:
    if not TEST_DATABASE_URL:
        pytest.skip("set TEST_DATABASE_URL to a throwaway Postgres database")
    asyncio.run(_reset(TEST_DATABASE_URL))
    return TEST_DATABASE_URL


@pytest.fixture
def settings(database_url) -> Settings:
    return Settings(
        _env_file=None,
        database_url=database_url,
        public_base_url="https://phaedrus.test",
        twilio_account_sid="ACtest",
        twilio_auth_token="test-auth-token",
        phone_encryption_key=Fernet.generate_key().decode(),
        phone_hash_key="test-hash-key",
        max_concurrent_calls=2,
        max_calls_per_number_per_day=3,
    )


class Runner:
    """Stands in for the voice pipeline."""

    def __init__(self):
        self.sessions: list = []
        self.fail = False

    async def __call__(self, session, settings, repo):
        self.sessions.append(session)
        if self.fail:
            raise RuntimeError("pipeline died")
        await repo.add_turn(call_id=session.call_id, speaker="agent", text="Hi.")


@pytest.fixture
def runner():
    return Runner()


class Dialer:
    def __init__(self):
        self.hung_up: list[str] = []

    async def hang_up(self, twilio_sid):
        self.hung_up.append(twilio_sid)


@pytest.fixture
def dialer():
    return Dialer()


@pytest.fixture
def client(settings, runner, dialer):
    with TestClient(create_app(settings, call_runner=runner, dialer=dialer)) as client:
        client.settings = settings
        yield client
