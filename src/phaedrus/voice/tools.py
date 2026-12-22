"""The actions the Talker can take during a call: arrange a callback, stop calling."""

from __future__ import annotations

from collections.abc import Callable

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import FunctionCallParams, LLMService

from phaedrus.calls import CallSession
from phaedrus.config import Settings
from phaedrus.core import talker
from phaedrus.db.jobs import Jobs
from phaedrus.db.repo import Repo
from phaedrus.worker import PLACE_CALL


class CallActions:
    def __init__(
        self,
        *,
        session: CallSession,
        settings: Settings,
        repo: Repo,
        jobs: Jobs,
        last_caller_words: Callable[[], str],
        on_call_should_end: Callable[[], None],
    ):
        """
        Args:
            last_caller_words: What the caller said in their latest turn. This, not
                anything the model reports, is stored as the words of consent.
            on_call_should_end: Called once the call should end after the next reply.
        """
        self._session = session
        self._settings = settings
        self._repo = repo
        self._jobs = jobs
        self._last_caller_words = last_caller_words
        self._on_call_should_end = on_call_should_end

    def schema(self) -> ToolsSchema:
        return ToolsSchema(
            standard_tools=[
                FunctionSchema(**tool) for tool in talker.tools(self._settings.callback_max_minutes)
            ]
        )

    def register(self, llm: LLMService) -> None:
        llm.register_function(talker.SCHEDULE_CALLBACK, self._schedule_callback)
        llm.register_function(talker.STOP_CALLING, self._stop_calling)

    async def schedule_callback(self, minutes_from_now: object) -> dict:
        try:
            minutes = int(minutes_from_now)
        except (TypeError, ValueError):
            minutes = 5
        minutes = max(1, min(minutes, self._settings.callback_max_minutes))
        words = self._last_caller_words()
        if not words:
            return {"arranged": False, "reason": "They haven't agreed out loud yet. Ask first."}

        await self._repo.record_consent(
            caller_id=self._session.caller_id,
            kind="callback",
            words=words,
            call_id=self._session.call_id,
        )
        queued = await self._jobs.enqueue(
            PLACE_CALL,
            {
                "caller_id": str(self._session.caller_id),
                "follows_call_id": str(self._session.call_id),
            },
            delay_secs=minutes * 60,
            # One callback per call, however many times the model asks.
            idempotency_key=f"callback:{self._session.call_id}",
        )
        if not queued:
            return {
                "arranged": True,
                "note": "A callback from this call was already arranged. Say goodbye.",
            }
        self._on_call_should_end()
        return {
            "arranged": True,
            "minutes_from_now": minutes,
            "next": "Repeat the time back in a few words and say goodbye.",
        }

    async def stop_calling(self) -> dict:
        await self._repo.opt_out(self._session.caller_id)
        cancelled = await self._jobs.cancel_for_caller(self._session.caller_id)
        logger.info("caller {} opted out; {} job(s) cancelled", self._session.caller_id, cancelled)
        self._on_call_should_end()
        return {
            "stopped": True,
            "next": "Confirm that every future call is cancelled, and say goodbye.",
        }

    async def _schedule_callback(self, params: FunctionCallParams) -> None:
        await params.result_callback(
            await self.schedule_callback(params.arguments.get("minutes_from_now"))
        )

    async def _stop_calling(self, params: FunctionCallParams) -> None:
        await params.result_callback(await self.stop_calling())
