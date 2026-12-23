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
from phaedrus.worker import BUILD_MAP, PLACE_CALL


class CallActions:
    def __init__(
        self,
        *,
        session: CallSession,
        settings: Settings,
        repo: Repo,
        jobs: Jobs,
        caller_words: Callable[[], list[str]],
        on_call_should_end: Callable[[], None],
        may_call: bool = True,
        on_data_deleted: Callable[[], None] | None = None,
    ):
        """
        Args:
            caller_words: Each thing the caller has said on this call, in order. The
                last one, not anything the model reports, is stored as the words of
                consent. All of them become the topic's baseline.
            on_call_should_end: Called once the call should end after the next reply.
            may_call: Whether we are able and allowed to phone this caller. When
                False, only deleting their data is on offer.
            on_data_deleted: Called once their data is gone, so nothing more is saved.
        """
        self._session = session
        self._settings = settings
        self._repo = repo
        self._jobs = jobs
        self._caller_words = caller_words
        self._topic_id = session.topic_id
        self._on_call_should_end = on_call_should_end
        self.may_call = may_call
        self._on_data_deleted = on_data_deleted

    def schema(self) -> ToolsSchema:
        return ToolsSchema(
            standard_tools=[
                FunctionSchema(**tool)
                for tool in talker.tools(
                    self._settings.callback_max_minutes, may_call=self.may_call
                )
            ]
        )

    def register(self, llm: LLMService) -> None:
        llm.register_function(talker.DELETE_MY_DATA, self._delete_my_data)
        if self.may_call:
            llm.register_function(talker.SCHEDULE_CALLBACK, self._schedule_callback)
            llm.register_function(talker.STOP_CALLING, self._stop_calling)

    async def delete_my_data(self) -> dict:
        if self._on_data_deleted:
            self._on_data_deleted()  # First, so nothing said from here on is saved.
        await self._repo.delete_caller_data(self._session.caller_id)
        logger.info("caller {} had their data deleted", self._session.caller_id)
        self._on_call_should_end()
        return {"deleted": True, "next": "Tell them it's deleted, and say goodbye."}

    async def _delete_my_data(self, params: FunctionCallParams) -> None:
        await params.result_callback(await self.delete_my_data())

    async def schedule_callback(self, minutes_from_now: object, topic: object = None) -> dict:
        try:
            minutes = int(minutes_from_now)
        except (TypeError, ValueError):
            minutes = 5
        minutes = max(1, min(minutes, self._settings.callback_max_minutes))
        said = self._caller_words()
        if not said:
            return {"arranged": False, "reason": "They haven't agreed out loud yet. Ask first."}
        words = said[-1]

        if self._topic_id is None:
            # First time: name the topic, keep what they said about it, and start on a map.
            self._topic_id = await self._repo.create_topic(
                caller_id=self._session.caller_id,
                title=str(topic or "").strip() or "what we talked about",
                baseline=" ".join(said),
                call_id=self._session.call_id,
            )
            topic_id = self._topic_id
            await self._jobs.enqueue(
                BUILD_MAP,
                {"topic_id": str(topic_id), "call_id": str(self._session.call_id)},
                delay_secs=0,
                idempotency_key=f"map:{topic_id}:starter",
            )
        topic_id = self._topic_id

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
                "topic_id": str(topic_id),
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
            await self.schedule_callback(
                params.arguments.get("minutes_from_now"), params.arguments.get("topic")
            )
        )

    async def _stop_calling(self, params: FunctionCallParams) -> None:
        await params.result_callback(await self.stop_calling())
