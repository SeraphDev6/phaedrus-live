"""Apply SQL migrations in order. Run with `python -m phaedrus.db.migrate`."""

from __future__ import annotations

import asyncio
from importlib import resources

import asyncpg

from phaedrus.config import get_settings

_LOCK_ID = 7_420_001


async def migrate(database_url: str) -> list[str]:
    """Apply anything not yet applied. Returns the names it ran."""
    files = sorted(
        (f for f in resources.files("phaedrus.db.migrations").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    conn = await asyncpg.connect(database_url)
    try:
        # Two machines deploying at once must not both run the same file.
        await conn.execute("select pg_advisory_lock($1)", _LOCK_ID)
        await conn.execute(
            "create table if not exists schema_migrations ("
            " name text primary key, applied_at timestamptz not null default now())"
        )
        done = {r["name"] for r in await conn.fetch("select name from schema_migrations")}
        ran = []
        for f in files:
            if f.name in done:
                continue
            async with conn.transaction():
                await conn.execute(f.read_text())
                await conn.execute("insert into schema_migrations (name) values ($1)", f.name)
            ran.append(f.name)
        return ran
    finally:
        await conn.close()


def main() -> None:
    ran = asyncio.run(migrate(get_settings().database_url))
    print("applied: " + (", ".join(ran) if ran else "nothing to do"))


if __name__ == "__main__":
    main()
