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

from azure.cognitiveservices.speech import PropertyId, SpeechSynthesizer
from loguru import logger
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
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
from pipecat.services.deepgram.flux.stt import DeepgramFluxSTTService
from pipecat.services.deepgram.tts import DeepgramTTSService
from pipecat.services.groq.llm import GroqLLMService
from pipecat.services.llm_service import LLMService
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.turns.user_start import (
    MinWordsUserTurnStartStrategy,
    TranscriptionUserTurnStartStrategy,
)
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from phaedrus import classifier
from phaedrus.calls import CallSession
from phaedrus.config import Settings
from phaedrus.core import talker
from phaedrus.core.calling import can_call_back
from phaedrus.core.costs import Usage, cost_of
from phaedrus.core.lesson import Assessment, LessonMap, check_assessment
from phaedrus.core.progress import LessonProgress
from phaedrus.core.turn_state import Cue, Line, Timing, TurnKind, TurnStateMachine, words
from phaedrus.db.jobs import Jobs
from phaedrus.db.repo import Repo, Turn
from phaedrus.transcript import TranscriptRecorder
from phaedrus.voice.gate import OneQuestion, TurnGate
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
    # Talker replies the caller heard to the end. Not the greeting, not a fixed
    # line, not a reply they cut off.
    replies_heard: int = 0
    # False when the agent's last turn was cut off or was a fixed line: the
    # conversation has just been disrupted, so it is no moment for the offer.
    last_reply_clean: bool = False
    # `replies_heard` when the callback offer was last heard in full.
    offered_at: int | None = None
    # The reply now being made was asked to carry the offer.
    offering: bool = False
    # A known caller phoned in and chose a new topic: the lesson is off for this call.
    new_topic: bool = False
    # The greeting this call opened with, when it isn't one of the standard ones.
    opening: str = ""
    # The reply now being made has already asked the caller its question.
    reply_asked: bool = False
    # What they asked the lesson to be about instead, if they did.
    refocus: str = ""
    # Hang up once the agent's next reply has been spoken.
    end_after_reply: bool = False
    # True once our side has decided to end the call. If the call ends without
    # it, the line dropped or they hung up.
    we_ended: bool = False


# Grades one caller turn: (conversation so far, idea being worked on, the turn).
Grader = Callable[[list[tuple[str, str]], str, str], Awaitable[Assessment]]

# Turns shorter than this ("yeah", "hang on") aren't worth grading.
_MIN_WORDS_TO_GRADE = 4
# A turn the classifier read as confusion, a hold or a goodbye says nothing about
# the idea, so the Assessor isn't asked. None: nothing read it, so grade it.
_WORTH_GRADING = (None, TurnKind.ANSWER, TurnKind.STUCK, TurnKind.UNFINISHED)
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


# A first call: after the greeting, perhaps a narrowing question, the ask for their
# picture, then two or three turns on the soft spot. After that the next reply is
# the offer. If they'd rather keep going, it comes round again every few replies.
# Only replies the caller heard to the end count.
_WRAP_UP_AFTER_REPLIES = 4
_WRAP_UP_AGAIN_EVERY = 4


def _wrap_up_due(state: CallState) -> bool:
    if not state.last_reply_clean:
        return False  # They were just cut off, or cut us off. Not now.
    if state.offered_at is None:
        return state.replies_heard >= _WRAP_UP_AFTER_REPLIES
    return state.replies_heard - state.offered_at >= _WRAP_UP_AGAIN_EVERY


def _stt_service(settings: Settings) -> STTService:
    if settings.stt_vendor == "deepgram":
        return DeepgramFluxSTTService(
            api_key=settings.deepgram_api_key,
            settings=DeepgramFluxSTTService.Settings(
                model=settings.deepgram_stt_model,
                eot_threshold=settings.deepgram_eot_threshold,
                # Callers say our name, and it is not a word a recognizer expects.
                keyterm=[settings.agent_name],
            ),
        )
    return AzureSTTService(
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


def _tts_service(settings: Settings, pronounce) -> TTSService:
    if settings.tts_vendor == "deepgram":
        return DeepgramTTSService(
            api_key=settings.deepgram_api_key,
            sample_rate=settings.tts_sample_rate,
            settings=DeepgramTTSService.Settings(voice=settings.deepgram_tts_voice),
            text_transforms=[("*", pronounce)],
        )
    # The WebSocket service, not AzureHttpTTSService: it reports word timestamps,
    # which is how the stored agent turn holds only what was actually heard.
    return _PcmAzureTTSService(
        api_key=settings.azure_speech_key,
        region=settings.azure_speech_region,
        sample_rate=settings.tts_sample_rate,
        settings=AzureTTSService.Settings(voice=settings.tts_voice),
        # Sentence aggregation (the default) stays. This service makes one request
        # per chunk of text, so sending it single tokens would be slower and would
        # lose the word timing.
        text_transforms=[("*", pronounce)],
    )


def _user_turn_strategies(settings: Settings) -> UserTurnStrategies | None:
    if settings.stt_vendor == "deepgram":
        # Flux says when a turn starts and ends, and tells the aggregator so itself.
        # Strategies given here would override that.
        return None
    # Smart Turn v3, run locally, which listens to how something was said and not
    # just how long the silence is. Only its silence fallback is changed.
    stop = [
        TurnAnalyzerUserTurnStopStrategy(
            turn_analyzer=LocalSmartTurnAnalyzerV3(
                params=SmartTurnParams(stop_secs=settings.smart_turn_stop_secs)
            )
        )
    ]
    if settings.interrupt_min_words > 0:
        return UserTurnStrategies(
            start=[
                MinWordsUserTurnStartStrategy(min_words=settings.interrupt_min_words),
                TranscriptionUserTurnStartStrategy(),
            ],
            stop=stop,
        )
    return UserTurnStrategies(stop=stop)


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
        actions: What the Talker may do. None when we can't call this number.
        progress: On a lesson call, the map and where the caller stands on it.
        grade: The Assessor. Runs after each caller turn, never in the way of the reply.
        on_assessment: Called with each assessment that passed the checks.
    """
    state = state or CallState()

    def prompt_for(cue: Cue) -> str:
        state.offering = _wrap_up_due(state)
        return talker.system_prompt(
            talker.Situation(
                cue=cue,
                agent_name=settings.agent_name,
                callbacks_enabled=actions is not None,
                call=call,
                wrap_up=state.offering,
                # Built fresh for each reply, so it carries the latest grading.
                lesson_brief=progress.brief(opening=state.agent_turns <= 1)
                if progress and not state.new_topic
                else None,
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

    ungraded: list[str] = []
    settling: list[asyncio.Task] = []

    async def grade_when_settled() -> None:
        await asyncio.sleep(settings.grade_settle_secs)
        settling.clear()  # Past the wait: a later turn must not cancel the grading.
        text = " ".join(ungraded)
        ungraded.clear()
        if state.new_topic or len(words(text)) < _MIN_WORDS_TO_GRADE:
            return
        conversation = [
            ("caller" if m["role"] == "user" else "agent", m["content"])
            for m in context.get_messages()[-_GRADER_MESSAGES:]
            # A model's thinking is kept in the conversation too, and isn't a dict.
            if isinstance(m, dict)
            and m.get("role") in ("user", "assistant")
            and isinstance(m.get("content"), str)
        ]
        await grade_turn(text, conversation)

    def caller_said(text: str) -> None:
        state.caller_words.append(text)
        recorder.caller_said(text)
        if progress and grade and not state.new_topic and gate.last_kind in _WORTH_GRADING:
            ungraded.append(text)
            for waiting in settling:
                waiting.cancel()
            task = asyncio.create_task(grade_when_settled())
            settling[:] = [task]
            grading.add(task)
            task.add_done_callback(grading.discard)

    async def pronounce(text: str, _text_type) -> str:
        # Only the synthesizer sees this. The conversation keeps the real spelling.
        return talker.to_spoken(text, settings.agent_name, settings.agent_name_spoken)

    if settings.voice_mode == "gemini_live":
        # Imported here: that module needs Google's package, and this one doesn't.
        from phaedrus.voice import live

        return live.build_live_worker(
            transport,
            settings,
            recorder,
            state=state,
            # The greeting and "time is up" are said exactly, by the usual voice.
            fixed_voice=_tts_service(settings, pronounce),
            messages=messages,
            call=call,
            actions=actions,
            progress=progress,
            grade=grade,
            on_assessment=on_assessment,
            usage=usage,
            latency=_latency_observer(recorder),
            sample_rate=PHONE_SAMPLE_RATE,
        )

    stt = _stt_service(settings)
    llm = _talker_service(settings, prompt_for(Cue.ANSWER))
    tts = _tts_service(settings, pronounce)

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

    async def read_turn(agent_said: str, caller_said: str, on_hold: bool):
        return await classifier.classify(
            settings, agent_said=agent_said, caller_said=caller_said, on_hold=on_hold
        )

    gate = TurnGate(
        machine=TurnStateMachine(
            Timing(
                listen_secs=settings.listen_secs,
                think_secs=settings.think_secs,
                hold_check_in_secs=settings.hold_check_in_secs,
                hold_limit_secs=settings.hold_limit_secs,
                # Deepgram ends a turn when the words say it's over, not on a pause.
                trailing_means_thinking=settings.stt_vendor != "deepgram",
            )
        ),
        context=context,
        prompt_for=prompt_for,
        line_for=lambda which: talker.line(which, callbacks_enabled=actions is not None),
        on_caller_turn=caller_said,
        on_end_call=lambda: setattr(state, "we_ended", True),
        classify=read_turn if settings.turn_classifier and settings.groq_api_key else None,
    )

    # Everything the agent says without the Talker.
    fixed_lines = {talker.line(which, callbacks_enabled=actions is not None) for which in Line}
    fixed_lines |= {
        opening(settings.agent_name)
        for opening in (talker.greeting, talker.callback_greeting, talker.redial_greeting)
    }
    fixed_lines.add(state.opening)

    @aggregators.assistant().event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(_aggregator, message):
        recorder.agent_said(message.content, interrupted=message.interrupted)
        if message.content.strip():
            state.agent_turns += 1
            offering, state.offering = state.offering, False
            from_talker = message.content.strip() not in fixed_lines
            state.last_reply_clean = from_talker and not message.interrupted
            if state.last_reply_clean:
                state.replies_heard += 1
                # Asked to offer and actually did. If it asked something else
                # instead, the next reply is asked again.
                if offering and talker.makes_the_offer(message.content):
                    state.offered_at = state.replies_heard
        if state.end_after_reply and message.content.strip():
            state.we_ended = True
            # The goodbye has been said. Ends the call once its audio has played.
            await worker.stop_when_done()

    latency = _latency_observer(recorder)

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            aggregators.user(),
            gate,
            llm,
            OneQuestion(on_asked=lambda asked: setattr(state, "reply_asked", asked)),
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


def _latency_observer(recorder: TranscriptRecorder) -> UserBotLatencyObserver:
    """Times each reply from the caller stopping to the agent starting."""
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

    return latency


def _talker_service(settings: Settings, system_instruction: str) -> LLMService:
    if settings.talker_vendor == "groq":
        return GroqLLMService(
            api_key=settings.groq_api_key,
            settings=GroqLLMService.Settings(
                model=settings.groq_talker_model,
                # A reasoning model. Anything above low spends the speed gain before
                # the first word. Its reasoning arrives apart from the reply and is
                # never spoken. The limit leaves room for it.
                reasoning_effort="low",
                max_completion_tokens=settings.talker_max_tokens * 4,
                system_instruction=system_instruction,
            ),
        )
    return AnthropicLLMService(
        api_key=settings.anthropic_api_key,
        settings=AnthropicLLMService.Settings(
            model=settings.talker_model,
            # Haiku 5.5 thinks before it answers, and Pipecat runs it at low effort
            # because it can't be switched off cleanly. That thinking counts against
            # this limit: at 200 it sometimes used all of it and said nothing.
            max_tokens=settings.talker_max_tokens * 6,
            effort="low",
            thinking=AnthropicLLMService.ThinkingConfig(
                type="adaptive" if settings.talker_thinking else "disabled"
            ),
            system_instruction=system_instruction,
        ),
    )


class _PcmAzureTTSService(AzureTTSService):
    """Azure's voice, with two changes to how Pipecat drives it.

    Plain PCM. By default the Speech SDK asks Azure for compressed audio and decodes
    it with the operating system's codec. On macOS that decoder failed on the first
    call ("Codec decoding is not started within 2s") and then crashed the whole
    server. Phone audio is small, so there is nothing to gain from compressing it.

    A warm connection. Pipecat stops the synthesizer every time the caller starts
    to speak, which drops Azure's connection, so the first sentence of every reply
    paid about 400 ms to reconnect. Azure finishes a sentence long before it has
    played, so there is usually nothing to stop. Now it is only stopped mid-sentence.
    """

    _synthesizing = False

    async def setup(self, setup):
        await super().setup(setup)
        # The setting is only read when a synthesizer is made, so make it again.
        self._speech_config.set_property(
            PropertyId.SpeechServiceConnection_SynthEnableCompressedAudioTransmission, "false"
        )
        synthesizer = SpeechSynthesizer(speech_config=self._speech_config, audio_config=None)
        synthesizer.synthesizing.connect(self._handle_synthesizing)
        synthesizer.synthesis_completed.connect(self._handle_completed)
        synthesizer.synthesis_canceled.connect(self._handle_canceled)
        synthesizer.synthesis_word_boundary.connect(self._handle_word_boundary)
        synthesizer.synthesis_completed.connect(self._synthesis_over)
        synthesizer.synthesis_canceled.connect(self._synthesis_over)
        self._speech_synthesizer = synthesizer

    def _synthesis_over(self, _evt):
        self._synthesizing = False

    async def run_tts(self, text: str, context_id: str):
        # If this never clears, every interruption stops the synthesizer, as before.
        self._synthesizing = True
        async for frame in super().run_tts(text, context_id):
            yield frame

    async def _handle_interruption(self, frame, direction):
        if self._synthesizing:
            self._synthesizing = False
            await super()._handle_interruption(frame, direction)
            return
        # Nothing is being synthesized: do everything but stop the synthesizer.
        synthesizer, self._speech_synthesizer = self._speech_synthesizer, None
        try:
            await super()._handle_interruption(frame, direction)
        finally:
            self._speech_synthesizer = synthesizer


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
    caller = await repo.get_caller(session.caller_id)
    may_call = bool(
        settings.callbacks_enabled
        and caller
        and not caller.opted_out
        and can_call_back(caller.phone)
    )
    # A known caller who phoned in is offered the topic they were on. Without
    # callbacks there are no lessons, so they get a first call like anyone else.
    returning = not outbound and session.kind == "lesson" and may_call
    progress = None
    lesson_map = (
        await repo.latest_map(session.topic_id)
        if session.topic_id and (outbound or returning)
        else None
    )
    topic = await repo.get_topic(session.topic_id) if returning and lesson_map else None
    returning = topic is not None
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

    actions = None
    if may_call:

        def end_after_reply() -> None:
            state.end_after_reply = True

        def lesson_changed(focus: str) -> None:
            logger.info("call {}: lesson to be rebuilt around {!r}", session.call_sid, focus)
            state.refocus = focus

        async def start_new_topic() -> None:
            logger.info("call {}: they chose a new topic", session.call_sid)
            state.new_topic = True
            await repo.start_over(session.call_id)

        actions = CallActions(
            session=session,
            settings=settings,
            repo=repo,
            jobs=jobs,
            caller_words=lambda: state.caller_words,
            on_call_should_end=end_after_reply,
            on_new_topic=start_new_topic if returning else None,
            on_lesson_changed=lesson_changed if lesson_map else None,
            asked_already=lambda: state.reply_asked,
        )

    grade = None
    if progress:
        grader = assessor.build_assessor(assessor.assessor_model(settings))

        async def grade(conversation, target_id, latest):
            return await assessor.assess(
                grader, progress.map, conversation, target_id, latest, usage=assessor_usage
            )

    async def on_assessment(assessment: Assessment) -> None:
        await repo.add_assessment(
            topic_id=session.topic_id,
            call_id=session.call_id,
            assessment=assessment.model_dump(mode="json"),
        )

    messages = conversation_so_far(earlier_call=earlier_call, this_call=this_call)
    if progress and not messages:
        note = talker.RETURNING_NOTE if returning else talker.CALLBACK_NOTE
        messages = [{"role": "developer", "content": note}]
    if returning:
        state.opening = talker.returning_greeting(settings.agent_name, topic.title)

    recorder = TranscriptRecorder(repo, session.call_id)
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
        if returning:
            line = state.opening
        elif session.redial:
            line = talker.redial_greeting(settings.agent_name)
        elif outbound:
            line = talker.callback_greeting(settings.agent_name)
        else:
            line = talker.greeting(settings.agent_name)
        await worker.queue_frames([TTSSpeakFrame(line)])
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
        usage.assessor_cache_read_tokens = assessor_usage.cache_read_tokens
        usage.assessor_cache_write_tokens = assessor_usage.cache_write_tokens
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

    if progress and not state.new_topic:
        # Only a call we placed is redialed if it drops. They can phone in again.
        await after_lesson(
            session, settings, repo, jobs, state, progress, may_call=may_call and outbound
        )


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
    if not state.refocus:
        await repo.set_resume_idea(session.call_id, progress.target_id)
    await jobs.enqueue(
        BUILD_MAP,
        {
            "topic_id": str(session.topic_id),
            "call_id": str(session.call_id),
            "full": True,
            # They asked for a different lesson: start over, don't adapt the old one.
            "fresh": bool(state.refocus),
        },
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
