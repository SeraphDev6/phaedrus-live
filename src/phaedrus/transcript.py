"""Saves the transcript of a call without making the conversation wait for Postgres."""

from __future__ import annotations

import asyncio
from uuid import UUID

from loguru import logger

from phaedrus.core.talker import MAX_WORDS_PER_TURN, word_count
from phaedrus.db.repo import Repo


class TranscriptRecorder:
    """Turns are queued in the order they happened and written by one task."""

    def __init__(self, repo: Repo, call_id: UUID):
        self._repo = repo
        self._call_id = call_id
        self._queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self._latency_ms: int | None = None
        self._stopped = False
        self._writer = asyncio.create_task(self._write())

    def stop(self) -> None:
        """Save nothing more. The caller asked for their data to be deleted."""
        self._stopped = True

    def caller_said(self, text: str) -> None:
        if self._stopped:
            return
        self._queue.put_nowait({"speaker": "caller", "text": text})

    def agent_said(self, text: str, *, interrupted: bool = False) -> None:
        """`text` must be only what was played aloud, not what was generated."""
        latency_ms, self._latency_ms = self._latency_ms, None
        if self._stopped or not text.strip():
            return  # Nothing to save: deleted, or interrupted before a word got out.
        if word_count(text) > MAX_WORDS_PER_TURN:
            logger.warning("agent turn over {} words: {!r}", MAX_WORDS_PER_TURN, text)
        self._queue.put_nowait(
            {
                "speaker": "agent",
                "text": text,
                "was_interrupted": interrupted,
                "latency_ms": latency_ms,
            }
        )

    def latency(self, seconds: float) -> None:
        """Caller finished -> first audio out, for the agent turn now starting."""
        self._latency_ms = round(seconds * 1000)

    async def close(self) -> None:
        """Wait for everything queued to be written."""
        self._queue.put_nowait(None)
        await self._writer

    async def _write(self) -> None:
        while (turn := await self._queue.get()) is not None:
            try:
                await self._repo.add_turn(call_id=self._call_id, **turn)
            except Exception:
                # A lost row is bad. A dropped call because of one is worse.
                logger.exception("could not save a turn for call {}", self._call_id)
