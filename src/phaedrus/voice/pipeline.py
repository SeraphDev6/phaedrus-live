"""One Pipecat pipeline per call. The only package that imports Pipecat.

    phone audio > speech-to-text > caller turn > gate > Talker > voice > phone audio
                                                                        > agent turn

Settings here follow SPEC section 6. They are first guesses to tune in a car.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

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
from phaedrus.core.turn_state import Cue, Timing, TurnStateMachine
from phaedrus.db.jobs import Jobs
from phaedrus.db.repo import Repo, Turn
from phaedrus.transcript import TranscriptRecorder
from phaedrus.voice.gate import TurnGate
from phaedrus.voice.tools import CallActions

PHONE_SAMPLE_RATE = 8000


@dataclass
class CallState:
    """What the parts of one call's pipeline need to tell each other."""

    last_caller_words: str = ""
    # Hang up once the agent's next reply has been spoken.
    end_after_reply: bool = False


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
) -> tuple[PipelineWorker, TurnGate]:
    """Wire up one call's pipeline. Makes no network calls until it is run.

    Args:
        messages: The conversation so far, if this call continues one.
        call: "onboarding" when they phoned us, "callback" when we phoned them.
        actions: What the Talker may do. None when we can't call this number.
    """
    state = state or CallState()

    def prompt_for(cue: Cue) -> str:
        return talker.system_prompt(
            talker.Situation(
                cue=cue,
                agent_name=settings.agent_name,
                callbacks_enabled=actions is not None,
                call=call,
            )
        )

    def caller_said(text: str) -> None:
        state.last_caller_words = text
        recorder.caller_said(text)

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
        line_for=lambda which: talker.line(which, callbacks_enabled=actions is not None),
        on_caller_turn=caller_said,
    )

    @aggregators.assistant().event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(_aggregator, message):
        recorder.agent_said(message.content, interrupted=message.interrupted)
        if state.end_after_reply and message.content.strip():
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
        observers=[latency],
    )
    return worker, gate


async def run_call(session: CallSession, settings: Settings, repo: Repo) -> None:
    """Hold the conversation. Returns when the call is over."""
    outbound = session.direction == "outbound"
    this_call = await repo.list_turns(session.call_id) if session.resumed else []
    earlier_call = await repo.list_turns(session.follows_call_id) if session.follows_call_id else []

    state = CallState()
    caller = await repo.get_caller(session.caller_id)
    actions = None
    if (
        settings.callbacks_enabled
        and caller
        and not caller.opted_out
        and can_call_back(caller.phone)
    ):

        def end_after_reply() -> None:
            state.end_after_reply = True

        actions = CallActions(
            session=session,
            settings=settings,
            repo=repo,
            jobs=Jobs(repo.pool),
            last_caller_words=lambda: state.last_caller_words,
            on_call_should_end=end_after_reply,
        )

    recorder = TranscriptRecorder(repo, session.call_id)
    transport = build_transport(session, settings)
    worker, gate = build_worker(
        transport,
        settings,
        recorder,
        messages=conversation_so_far(earlier_call=earlier_call, this_call=this_call),
        call="callback" if outbound else "onboarding",
        state=state,
        actions=actions,
    )

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_transport, _websocket):
        if this_call:
            gate.expect_reply(Cue.RECONNECTED)
            await worker.queue_frames([LLMRunFrame()])
            return
        opening = talker.callback_greeting if outbound else talker.greeting
        await worker.queue_frames([TTSSpeakFrame(opening(settings.agent_name))])
        await repo.mark_disclosed(session.call_id)

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_transport, _websocket):
        await worker.cancel()

    async def enforce_time_limit():
        await asyncio.sleep(settings.max_call_minutes * 60)
        logger.info("call {} reached the time limit", session.call_sid)
        await worker.queue_frames([TTSSpeakFrame(talker.time_is_up(settings.agent_name))])
        await worker.stop_when_done()

    limit = asyncio.create_task(enforce_time_limit())
    try:
        await PipelineRunner(handle_sigint=False).run(worker)
    finally:
        limit.cancel()
        await recorder.close()
