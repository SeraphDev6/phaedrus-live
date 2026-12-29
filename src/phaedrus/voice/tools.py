"""The actions the Talker can take during a call: arrange a callback, stop calling."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import FunctionCallResultProperties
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
        on_new_topic: Callable[[], Awaitable[None]] | None = None,
        on_lesson_changed: Callable[[str], None] | None = None,
        asked_already: Callable[[], bool] = lambda: False,
    ):
        """
        Args:
            caller_words: Each thing the caller has said on this call, in order. The
                last one, not anything the model reports, is stored as the words of
                consent. All of them become the topic's baseline.
            on_call_should_end: Called once the call should end after the next reply.
            on_new_topic: Given when a known caller phoned in and was offered their
                earlier topic. Called if they choose a new one instead.
            on_lesson_changed: Given on a lesson call. Called with the new focus when
                they ask for the lesson to be about something else.
            asked_already: True if the reply that is using an action has already put
                a question to the caller, so nothing more should be said after it.
        """
        self._session = session
        self._settings = settings
        self._repo = repo
        self._jobs = jobs
        self._caller_words = caller_words
        self._topic_id = session.topic_id
        self._on_call_should_end = on_call_should_end
        self._on_new_topic = on_new_topic
        self._on_lesson_changed = on_lesson_changed
        self._asked_already = asked_already
        # True once we've told the Talker to ask whether they want calls to stop.
        self._stop_asked = False

    def schema(self) -> ToolsSchema:
        return ToolsSchema(
            standard_tools=[
                FunctionSchema(**tool)
                for tool in talker.tools(
                    self._settings.callback_max_minutes,
                    new_topic=self._on_new_topic is not None,
                    change_lesson=self._on_lesson_changed is not None,
                )
            ]
        )

    def register(self, llm: LLMService) -> None:
        llm.register_function(talker.SCHEDULE_CALLBACK, self._schedule_callback)
        llm.register_function(talker.STOP_CALLING, self._stop_calling)
        if self._on_new_topic is not None:
            llm.register_function(talker.NEW_TOPIC, self._new_topic)
        if self._on_lesson_changed is not None:
            llm.register_function(talker.CHANGE_LESSON, self._change_lesson)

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

    async def change_lesson(self, focus: object) -> dict:
        focus = str(focus or "").strip()
        said = self._caller_words()
        if not focus or not said or self._topic_id is None or self._on_lesson_changed is None:
            return {
                "arranged": False,
                "reason": "Ask them what they want the lesson to be about.",
            }
        minutes = 5
        await self._repo.set_topic_title(self._topic_id, focus)
        await self._repo.record_consent(
            caller_id=self._session.caller_id,
            kind="callback",
            words=said[-1],
            call_id=self._session.call_id,
        )
        await self._jobs.enqueue(
            PLACE_CALL,
            {
                "caller_id": str(self._session.caller_id),
                "follows_call_id": str(self._session.call_id),
                "topic_id": str(self._topic_id),
            },
            delay_secs=minutes * 60,
            idempotency_key=f"callback:{self._session.call_id}",
        )
        # The map is rebuilt from scratch when this call ends.
        self._on_lesson_changed(focus)
        self._on_call_should_end()
        return {
            "arranged": True,
            "minutes_from_now": minutes,
            "next": "Tell them you'll rebuild the lesson around that and call back in "
            "five minutes. Say goodbye.",
        }

    async def stop_calling(self) -> dict:
        # Opting out is for good, so the model's word isn't enough. They must have
        # said it, or said yes when asked exactly that.
        said = self._caller_words()
        explicit = any(talker.asks_to_stop_calls(turn) for turn in said[-2:])
        confirmed = self._stop_asked and bool(said) and talker.affirms(said[-1])
        if not (explicit or confirmed):
            self._stop_asked = True
            logger.info("stop_calling refused: the caller didn't ask for calls to stop")
            return {
                "stopped": False,
                "reason": "They have not said they want no more calls. Nothing was "
                "cancelled, so don't say it was. If they only want to end this call, say "
                "goodbye. If you think they want the calls to stop for good, ask exactly "
                "that, and use this again only after they say yes.",
            }
        await self._repo.opt_out(self._session.caller_id)
        cancelled = await self._jobs.cancel_for_caller(self._session.caller_id)
        logger.info("caller {} opted out; {} job(s) cancelled", self._session.caller_id, cancelled)
        self._on_call_should_end()
        return {
            "stopped": True,
            "next": "Confirm that every future call is cancelled, and say goodbye.",
        }

    async def new_topic(self) -> dict:
        if self._on_new_topic is not None:
            # A callback from this call now belongs to a topic that doesn't exist yet.
            self._topic_id = None
            await self._on_new_topic()
        return {"started": True, "next": "Ask what they'd like to understand, in one question."}

    async def _new_topic(self, params: FunctionCallParams) -> None:
        # If the reply already asked them something before using the action, the
        # model must not speak again when it returns: that answers its own question.
        await params.result_callback(
            await self.new_topic(),
            properties=FunctionCallResultProperties(run_llm=not self._asked_already()),
        )

    async def _change_lesson(self, params: FunctionCallParams) -> None:
        await params.result_callback(await self.change_lesson(params.arguments.get("focus")))

    async def _schedule_callback(self, params: FunctionCallParams) -> None:
        await params.result_callback(
            await self.schedule_callback(
                params.arguments.get("minutes_from_now"), params.arguments.get("topic")
            )
        )

    async def _stop_calling(self, params: FunctionCallParams) -> None:
        await params.result_callback(await self.stop_calling())
