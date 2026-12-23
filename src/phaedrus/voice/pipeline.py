"""One Pipecat pipeline per call. The only package that imports Pipecat.

    phone audio > speech-to-text > caller turn > gate > Talker > voice > phone audio
                                                                        > agent turn

Settings here follow SPEC section 6. They are first guesses to tune in a car.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import LLMRunFrame, TTSSpeakFrame
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.serializers.twilio import TwilioFrameSerializer
from pipecat.services.anthropic.llm import AnthropicLLMService
from pipecat.services.azure.stt import AzureSTTService
from pipecat.services.azure.tts import AzureTTSService
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.turns.user_start import (
    MinWordsUserTurnStartStrategy,
    TranscriptionUserTurnStartStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from phaedrus.calls import CallSession
from phaedrus.config import Settings
from phaedrus.core import talker
from phaedrus.core.calling import can_call_back
from phaedrus.core.costs import Usage, cost_of
from phaedrus.core.lesson import Assessment, LessonMap, check_assessment
from phaedrus.core.progress import LessonProgress
from phaedrus.core.turn_state import Cue, Timing, TurnStateMachine, words
from phaedrus.db.jobs import Jobs
from phaedrus.db.repo import Repo, Turn
from phaedrus.transcript import TranscriptRecorder
from phaedrus.voice.gate import TurnGate
from phaedrus.voice.tools import CallActions
from phaedrus.voice.usage import UsageMeter
from phaedrus.worker import BUILD_MAP, PLACE_CALL

PHONE_SAMPLE_RATE = 8000


@dataclass
class CallState:
    """What the parts of one call's pipeline need to tell each other."""

    # Each thing the caller has said on this call, in order.
    caller_words: list[str] = field(default_factory=list)
    agent_turns: int = 0
    # Hang up once the agent's next reply has been spoken.
    end_after_reply: bool = False
    # True once our side has decided to end the call. If the call ends without
    # it, the line dropped or they hung up.
    we_ended: bool = False
    # The caller had their data deleted during this call. Save nothing more.
    data_deleted: bool = False


# Grades one caller turn: (conversation so far, idea being worked on, the turn).
Grader = Callable[[list[tuple[str, str]], str, str], Awaitable[Assessment]]

# Turns shorter than this ("yeah", "hang on") aren't worth grading.
_MIN_WORDS_TO_GRADE = 4
# How much recent conversation the Assessor sees.
_GRADER_MESSAGES = 12


def build_transport(session: CallSession, settings: Settings) -> FastAPIWebsocketTransport:
    serializer = TwilioFrameSerializer(
        stream_sid=session.stream_sid,
        call_sid=session.call_sid,
        account_sid=settings.twilio_account_sid,
        auth_token=settings.twilio_auth_token,
        # Hangs up the call when the pipeline ends. Keep it on.
    )
    return FastAPIWebsocketTransport(
        websocket=session.websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=serializer,
        ),
    )


def _user_turn_strategies(settings: Settings) -> UserTurnStrategies:
    # The stop strategy is left at Pipecat's default: Smart Turn v3, run locally,
    # which listens to how something was said and not just how long the silence is.
    if settings.interrupt_min_words > 0:
        return UserTurnStrategies(
            start=[
                MinWordsUserTurnStartStrategy(min_words=settings.interrupt_min_words),
                TranscriptionUserTurnStartStrategy(),
            ]
        )
    return UserTurnStrategies()


def _messages(turns: list[Turn]) -> list[dict]:
    return [
        {"role": "user" if t.speaker == "caller" else "assistant", "content": t.text} for t in turns
    ]


def conversation_so_far(*, earlier_call: list[Turn], this_call: list[Turn]) -> list[dict]:
    """The saved conversation: the call this one follows, then this call up to a reconnect."""
    messages = _messages(earlier_call)
    if earlier_call:
        messages.append({"role": "developer", "content": talker.CALLBACK_NOTE})
    return messages + _messages(this_call)


def build_worker(
    transport: BaseTransport,
    settings: Settings,
    recorder: TranscriptRecorder,
    *,
    messages: list[dict] | None = None,
    call: str = "onboarding",
    state: CallState | None = None,
    actions: CallActions | None = None,
    progress: LessonProgress | None = None,
    grade: Grader | None = None,
    on_assessment: Callable[[Assessment], Awaitable[None]] | None = None,
    usage: Usage | None = None,
) -> tuple[PipelineWorker, TurnGate]:
    """Wire up one call's pipeline. Makes no network calls until it is run.

    Args:
        messages: The conversation so far, if this call continues one.
        call: "onboarding" when they phoned us, "callback" when we phoned them.
        actions: What the Talker may do.
        progress: On a lesson call, the map and where the caller stands on it.
        grade: The Assessor. Runs after each caller turn, never in the way of the reply.
        on_assessment: Called with each assessment that passed the checks.
    """
    state = state or CallState()

    def prompt_for(cue: Cue) -> str:
        return talker.system_prompt(
            talker.Situation(
                cue=cue,
                agent_name=settings.agent_name,
                callbacks_enabled=bool(actions and actions.may_call),
                call=call,
                # Built fresh for each reply, so it carries the latest grading.
                lesson_brief=progress.brief(opening=state.agent_turns <= 1) if progress else None,
            )
        )

    grading: set[asyncio.Task] = set()

    async def grade_turn(text: str, conversation: list[tuple[str, str]]) -> None:
        # One turn behind by design: the verdict steers the *next* reply. If this
        # is late or fails, the Talker carries on with the idea it has.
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

    def caller_said(text: str) -> None:
        state.caller_words.append(text)
        recorder.caller_said(text)
        if progress and grade and len(words(text)) >= _MIN_WORDS_TO_GRADE:
            conversation = [
                ("caller" if m["role"] == "user" else "agent", m["content"])
                for m in context.get_messages()[-_GRADER_MESSAGES:]
                if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)
            ]
            task = asyncio.create_task(grade_turn(text, conversation))
            grading.add(task)
            task.add_done_callback(grading.discard)

    async def pronounce(text: str, _text_type) -> str:
        # Only the synthesizer sees this. The conversation keeps the real spelling.
        return talker.to_spoken(text, settings.agent_name, settings.agent_name_spoken)

    stt = AzureSTTService(
        api_key=settings.azure_speech_key,
        region=settings.azure_speech_region,
        settings=AzureSTTService.Settings(
            # We quote people back accurately. The default masks words.
            profanity="raw",
            # Azure holds the final transcript until this much silence has passed,
            # so it adds directly to reply time. Too low splits sentences.
            segmentation_silence_timeout_ms=settings.stt_segmentation_silence_ms,
        ),
    )
    llm = AnthropicLLMService(
        api_key=settings.anthropic_api_key,
        settings=AnthropicLLMService.Settings(
            model=settings.talker_model,
            max_tokens=settings.talker_max_tokens,
            system_instruction=prompt_for(Cue.ANSWER),
        ),
    )
    # The WebSocket service, not AzureHttpTTSService: it reports word timestamps,
    # which is how the stored agent turn holds only what was actually heard.
    tts = AzureTTSService(
        api_key=settings.azure_speech_key,
        region=settings.azure_speech_region,
        sample_rate=settings.tts_sample_rate,
        settings=AzureTTSService.Settings(voice=settings.tts_voice),
        # Sentence aggregation (the default) stays. This service makes one request
        # per chunk of text, so sending it single tokens would be slower and would
        # lose the word timing.
        text_transforms=[("*", pronounce)],
    )

    if actions is not None:
        actions.register(llm)
        context = LLMContext(messages=messages or [], tools=actions.schema())
    else:
        context = LLMContext(messages=messages or [])
    aggregators = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            user_turn_strategies=_user_turn_strategies(settings),
            user_turn_stop_timeout=settings.user_turn_stop_timeout,
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=settings.vad_stop_secs)),
        ),
    )

    gate = TurnGate(
        machine=TurnStateMachine(
            Timing(
                listen_secs=settings.listen_secs,
                think_secs=settings.think_secs,
                hold_check_in_secs=settings.hold_check_in_secs,
                hold_limit_secs=settings.hold_limit_secs,
            )
        ),
        context=context,
        prompt_for=prompt_for,
        line_for=lambda which: talker.line(
            which, callbacks_enabled=bool(actions and actions.may_call)
        ),
        on_caller_turn=caller_said,
        on_end_call=lambda: setattr(state, "we_ended", True),
    )

    @aggregators.assistant().event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(_aggregator, message):
        recorder.agent_said(message.content, interrupted=message.interrupted)
        if message.content.strip():
            state.agent_turns += 1
        if state.end_after_reply and message.content.strip():
            state.we_ended = True
            # The goodbye has been said. Ends the call once its audio has played.
            await worker.stop_when_done()

    latency = UserBotLatencyObserver()

    @latency.event_handler("on_latency_measured")
    async def on_latency_measured(_observer, seconds: float):
        recorder.latency(seconds)

    @latency.event_handler("on_latency_breakdown")
    async def on_latency_breakdown(_observer, breakdown):
        # One line per reply, each stage separate, so we know which one to fix.
        stages = ", ".join(
            f"{c.key}={c.duration_secs * 1000:.0f}ms" for c in breakdown.contributions
        )
        logger.info("latency total={:.0f}ms {}", breakdown.total_secs * 1000, stages)

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            aggregators.user(),
            gate,
            llm,
            tts,
            transport.output(),
            aggregators.assistant(),
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            # Phone audio both ways, so nothing is resampled.
            audio_in_sample_rate=PHONE_SAMPLE_RATE,
            audio_out_sample_rate=PHONE_SAMPLE_RATE,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        observers=[latency, UsageMeter(usage or Usage())],
    )
    return worker, gate


async def run_call(session: CallSession, settings: Settings, repo: Repo) -> None:
    """Hold the conversation. Returns when the call is over."""
    from pydantic_ai import RunUsage

    from phaedrus import assessor

    outbound = session.direction == "outbound"
    usage, assessor_usage, started = Usage(outbound=outbound), RunUsage(), time.monotonic()
    jobs = Jobs(repo.pool)
    state = CallState()
    this_call = await repo.list_turns(session.call_id) if session.resumed else []

    # A lesson runs from the map, where the caller stands on it, and their own
    # words kept with each grading. Old transcripts are not loaded, so a thirtieth
    # call costs the same as a second one.
    progress = None
    lesson_map = await repo.latest_map(session.topic_id) if outbound and session.topic_id else None
    if lesson_map:
        history = [Assessment(**a) for a in await repo.list_assessments(session.topic_id)]
        progress = LessonProgress(
            LessonMap(**lesson_map), history, resume_idea_id=session.resume_idea_id
        )
        earlier_call = []
    else:
        # No map (the build failed, or this isn't a lesson). Continue from the
        # last conversation and don't pretend to have prepared more.
        earlier_call = (
            await repo.list_turns(session.follows_call_id) if session.follows_call_id else []
        )

    caller = await repo.get_caller(session.caller_id)
    may_call = bool(
        settings.callbacks_enabled
        and caller
        and not caller.opted_out
        and can_call_back(caller.phone)
    )
    recorder = TranscriptRecorder(repo, session.call_id)

    def end_after_reply() -> None:
        state.end_after_reply = True

    def data_deleted() -> None:
        state.data_deleted = True
        recorder.stop()

    actions = CallActions(
        session=session,
        settings=settings,
        repo=repo,
        jobs=jobs,
        caller_words=lambda: state.caller_words,
        on_call_should_end=end_after_reply,
        may_call=may_call,
        on_data_deleted=data_deleted,
    )

    grade = None
    if progress:
        grader = assessor.build_assessor(assessor.assessor_model(settings))

        async def grade(conversation, target_id, latest):
            return await assessor.assess(
                grader, progress.map, conversation, target_id, latest, usage=assessor_usage
            )

    async def on_assessment(assessment: Assessment) -> None:
        if state.data_deleted:
            return
        await repo.add_assessment(
            topic_id=session.topic_id,
            call_id=session.call_id,
            assessment=assessment.model_dump(mode="json"),
        )

    messages = conversation_so_far(earlier_call=earlier_call, this_call=this_call)
    if progress and not messages:
        messages = [{"role": "developer", "content": talker.CALLBACK_NOTE}]

    transport = build_transport(session, settings)
    worker, gate = build_worker(
        transport,
        settings,
        recorder,
        messages=messages,
        call="callback" if outbound else "onboarding",
        state=state,
        actions=actions,
        progress=progress,
        grade=grade,
        on_assessment=on_assessment,
        usage=usage,
    )

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_transport, _websocket):
        if this_call:
            gate.expect_reply(Cue.RECONNECTED)
            await worker.queue_frames([LLMRunFrame()])
            return
        if session.redial:
            opening = talker.redial_greeting
        else:
            opening = talker.callback_greeting if outbound else talker.greeting
        await worker.queue_frames([TTSSpeakFrame(opening(settings.agent_name))])
        await repo.mark_disclosed(session.call_id)

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_transport, _websocket):
        await worker.cancel()

    async def enforce_time_limit():
        await asyncio.sleep(settings.max_call_minutes * 60)
        logger.info("call {} reached the time limit", session.call_sid)
        state.we_ended = True
        await worker.queue_frames([TTSSpeakFrame(talker.time_is_up(settings.agent_name))])
        await worker.stop_when_done()

    async def start_landing():
        # At about 80% of the lesson's length, ask for the whole idea in one go.
        await asyncio.sleep(settings.lesson_minutes * 60 * 0.8)
        progress.landing = True

    timers = [asyncio.create_task(enforce_time_limit())]
    if progress:
        timers.append(asyncio.create_task(start_landing()))
    try:
        await PipelineRunner(handle_sigint=False).run(worker)
    finally:
        for timer in timers:
            timer.cancel()
        await recorder.close()
        usage.call_seconds = time.monotonic() - started
        usage.assessor_input_tokens = assessor_usage.input_tokens
        usage.assessor_output_tokens = assessor_usage.output_tokens
        cost = cost_of(usage, settings.rates)
        logger.info(
            "call {} cost about {:.1f} cents (Twilio {:.1f}, speech {:.1f}, models {:.1f})",
            session.call_sid,
            cost.total,
            cost.twilio,
            cost.speech,
            cost.model,
        )
        await repo.record_cost(
            session.call_id, twilio=cost.twilio, speech=cost.speech, model=cost.model
        )

    if progress and not state.data_deleted:
        await after_lesson(session, settings, repo, jobs, state, progress, may_call=may_call)


async def after_lesson(
    session: CallSession,
    settings: Settings,
    repo: Repo,
    jobs: Jobs,
    state: CallState,
    progress: LessonProgress,
    *,
    may_call: bool,
) -> None:
    """Once a lesson call is over: remember where it stopped, refresh the map, and
    call back once if the line dropped."""
    if not state.caller_words:
        return  # Nobody spoke: voicemail, or they hung up at hello.
    await repo.set_resume_idea(session.call_id, progress.target_id)
    await jobs.enqueue(
        BUILD_MAP,
        {"topic_id": str(session.topic_id), "call_id": str(session.call_id), "full": True},
        delay_secs=0,
        idempotency_key=f"map:{session.topic_id}:after:{session.call_id}",
    )

    call = await repo.get_call(session.call_id)
    dropped = not state.we_ended and not progress.landing and call and call.status != "missed"
    if dropped and may_call and not session.redial:
        # Call back once and resume at the same idea. A call that was itself a
        # redial is never redialed.
        await jobs.enqueue(
            PLACE_CALL,
            {
                "caller_id": str(session.caller_id),
                "follows_call_id": str(session.call_id),
                "topic_id": str(session.topic_id),
                "resume_idea_id": progress.target_id,
            },
            delay_secs=settings.redial_delay_secs,
            idempotency_key=f"redial:{session.call_id}",
        )
