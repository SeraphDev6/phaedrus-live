"""The speech-to-speech path: one model hears the caller and speaks (VOICE_MODE=gemini_live).

See docs/plans/speech-to-speech.md. This is the first step of that plan: can it hold a
phone conversation at all. What it keeps from the chained pipeline is everything around
the conversation: the fixed greeting, the actions, the transcript, grading, limits.

What it does not have yet:
- The turn state machine, the classifier and the per-turn instructions. The model takes
  its own turns, from one system prompt that stays the same for the whole call.
- Grading fed back during the call. Turns are still graded and stored, so the map and
  the next call have them, but this call's model isn't told.
- A checked cost. Its tokens are counted at the Talker's rates, which is wrong.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService
from pipecat.transports.base_transport import BaseTransport

from phaedrus.config import Settings
from phaedrus.core import talker
from phaedrus.core.costs import Usage
from phaedrus.core.lesson import Assessment, check_assessment
from phaedrus.core.progress import LessonProgress
from phaedrus.core.turn_state import Cue, words
from phaedrus.transcript import TranscriptRecorder
from phaedrus.voice.tools import CallActions
from phaedrus.voice.usage import UsageMeter

# Shown to the model once, after the Talker's usual instructions.
_LIVE_NOTE = """\
You hear the caller and speak to them directly. There is no transcript step, so go by \
what you hear, including their tone and their pauses. If they stop to think, wait. If \
they talk over you, stop and listen.
Anything in square brackets in the conversation is a note from the system, not \
something the caller said. Never read a note aloud.
They have already heard your greeting, in another voice. Don't greet them again."""

_STARTED = "[The call has started and they have heard your greeting. Wait for them to speak.]"

# Turns shorter than this aren't worth grading.
_MIN_WORDS_TO_GRADE = 4
_GRADER_MESSAGES = 12


class NoGate:
    """Stands in for the turn gate. The model takes its own turns, so nothing is gated."""

    last_kind = None

    def expect_reply(self, cue: Cue) -> None:
        pass


def build_live_worker(
    transport: BaseTransport,
    settings: Settings,
    recorder: TranscriptRecorder,
    *,
    state,
    fixed_voice,
    messages: list[dict] | None = None,
    call: str = "onboarding",
    actions: CallActions | None = None,
    progress: LessonProgress | None = None,
    grade: Callable[..., Awaitable[Assessment]] | None = None,
    on_assessment: Callable[[Assessment], Awaitable[None]] | None = None,
    usage: Usage | None = None,
    latency=None,
    sample_rate: int = 8000,
) -> tuple[PipelineWorker, NoGate]:
    """Wire up one call on the speech-to-speech model. Makes no network calls until run.

    Args:
        state: The call's shared state (`CallState`).
        fixed_voice: A text-to-speech service for the lines that must be said exactly:
            the greeting, with its disclosure, and "time is up".
        latency: The latency observer, if one is wanted.
    """
    system = (
        talker.system_prompt(
            talker.Situation(
                cue=Cue.ANSWER,
                agent_name=settings.agent_name,
                callbacks_enabled=actions is not None,
                call=call,
                lesson_brief=progress.brief(opening=True) if progress else None,
            )
        )
        + "\n\n"
        + _LIVE_NOTE
    )
    live_settings = GeminiLiveLLMService.Settings(voice=settings.gemini_live_voice)
    if settings.gemini_live_model:
        live_settings.model = settings.gemini_live_model
    llm = GeminiLiveLLMService(
        api_key=settings.google_api_key,
        system_instruction=system,
        settings=live_settings,
        # The greeting is a fixed line. The model speaks only once they have.
        inference_on_context_initialization=False,
    )

    # Notes kept under the "developer" role elsewhere go in as the caller's side
    # here, in brackets: that role is not one this model is sure to know.
    earlier = [{**m, "role": "user"} if m.get("role") == "developer" else m for m in messages or []]
    seeded = [*earlier, {"role": "user", "content": _STARTED}]
    if actions is not None:
        actions.register(llm)
        context = LLMContext(messages=seeded, tools=actions.schema())
    else:
        context = LLMContext(messages=seeded)
    aggregators = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=settings.vad_stop_secs)),
        ),
    )

    grading: set[asyncio.Task] = set()

    async def grade_turn(text: str) -> None:
        conversation = [
            ("caller" if m["role"] == "user" else "agent", m["content"])
            for m in context.get_messages()[-_GRADER_MESSAGES:]
            if isinstance(m, dict)
            and m.get("role") in ("user", "assistant")
            and isinstance(m.get("content"), str)
            and not m["content"].startswith("[")
        ]
        try:
            assessment = await grade(conversation, progress.target_id, text)
        except Exception as error:
            logger.warning("assessor failed: {!r}", error)
            return
        checked = check_assessment(assessment, progress.map, " ".join(state.caller_words))
        if checked is None:
            logger.info("assessment discarded: {}", assessment)
            return
        progress.apply(checked)
        if on_assessment:
            await on_assessment(checked)

    @aggregators.user().event_handler("on_user_turn_message_added")
    async def on_user_turn_message_added(_aggregator, message):
        text = (message.content or "").strip()
        if not text:
            return
        logger.debug("caller turn {!r} (speech-to-speech)", text)
        state.caller_words.append(text)
        recorder.caller_said(text)
        if progress and grade and len(words(text)) >= _MIN_WORDS_TO_GRADE:
            task = asyncio.create_task(grade_turn(text))
            grading.add(task)
            task.add_done_callback(grading.discard)

    @aggregators.assistant().event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(_aggregator, message):
        if not message.content.strip():
            return
        recorder.agent_said(message.content, interrupted=message.interrupted)
        state.agent_turns += 1
        if state.end_after_reply:
            state.we_ended = True
            await worker.stop_when_done()

    pipeline = Pipeline(
        [
            transport.input(),
            aggregators.user(),
            # Before the model, so it says our fixed lines and never the model's words:
            # the model's replies arrive as audio, with text alongside.
            fixed_voice,
            llm,
            transport.output(),
            aggregators.assistant(),
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=sample_rate,
            audio_out_sample_rate=sample_rate,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        observers=[o for o in (latency, UsageMeter(usage or Usage())) if o is not None],
    )
    return worker, NoGate()
