"""The gate, run inside a real Pipecat pipeline with the frames Pipecat would send it."""

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    EndWorkerFrame,
    LLMContextFrame,
    LLMContextUserTurnFrame,
    LLMUpdateSettingsFrame,
    TTSSpeakFrame,
    UserStartedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from phaedrus.core import talker
from phaedrus.core.turn_state import Cue, Timing, TurnKind, TurnStateMachine
from phaedrus.voice.gate import TurnGate

QUESTION = {"role": "assistant", "content": "What's your picture of how bonds work?"}
AGENT_SPOKE = [BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(), SleepFrame(0.05)]


def make_gate(messages=None, timing=None):
    context = LLMContext(messages=[QUESTION, *(messages or [])])
    kept: list[str] = []
    gate = TurnGate(
        machine=TurnStateMachine(timing),
        context=context,
        prompt_for=lambda cue: f"PROMPT {cue.value}",
        line_for=talker.line,
        on_caller_turn=kept.append,
    )
    return gate, context, kept


def caller_says(context: LLMContext, text: str):
    """What the user aggregator does at the end of a caller turn."""
    context.add_message({"role": "user", "content": text})
    return [LLMContextUserTurnFrame(text=text, timestamp=""), LLMContextFrame(context=context)]


async def run(gate, frames, expected, **kwargs):
    """Send frames through the gate. Returns what came out, less the speaking frames."""
    down, _ = await run_test(gate, frames_to_send=frames, **kwargs)
    down = [
        f for f in down if not isinstance(f, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame))
    ]
    assert [type(f).__name__ for f in down] == [t.__name__ for t in expected]
    return down


def prompts(frames) -> list[str]:
    return [f.delta.system_instruction for f in frames if isinstance(f, LLMUpdateSettingsFrame)]


async def test_an_answer_reaches_the_talker_with_its_cue():
    gate, context, kept = make_gate()
    down = await run(
        gate,
        [*AGENT_SPOKE, *caller_says(context, "The price falls when rates rise.")],
        [LLMContextUserTurnFrame, LLMUpdateSettingsFrame, LLMContextFrame],
    )
    assert prompts(down) == ["PROMPT answer"]
    assert kept == ["The price falls when rates rise."]


async def test_hang_on_gets_take_your_time_and_no_model_call():
    gate, context, kept = make_gate()
    down = await run(
        gate,
        [*AGENT_SPOKE, *caller_says(context, "Hang on, I'm merging.")],
        [LLMContextUserTurnFrame, TTSSpeakFrame],
    )
    assert down[1].text == "Take your time."
    assert kept == ["Hang on, I'm merging."]


async def test_chatter_during_a_hold_is_dropped_and_forgotten():
    gate, context, kept = make_gate()
    await run(
        gate,
        [
            *AGENT_SPOKE,
            *caller_says(context, "One sec."),
            *caller_says(context, "Left here."),
        ],
        [LLMContextUserTurnFrame, TTSSpeakFrame, LLMContextUserTurnFrame],
    )
    assert kept == ["One sec."]
    assert [m["content"] for m in context.get_messages()] == [QUESTION["content"], "One sec."]


async def test_trailing_off_is_kept_but_not_answered():
    gate, context, kept = make_gate()
    await run(
        gate,
        [
            *AGENT_SPOKE,
            *caller_says(context, "So it's, um"),
            *caller_says(context, "the old bond pays less than a new one."),
        ],
        [
            LLMContextUserTurnFrame,
            LLMContextUserTurnFrame,
            LLMUpdateSettingsFrame,
            LLMContextFrame,
        ],
    )
    assert kept == ["So it's, um", "the old bond pays less than a new one."]
    assert len(context.get_messages()) == 3


async def test_goodbye_replies_then_ends_the_call():
    gate, context, _ = make_gate()
    down = await run(
        gate,
        [*AGENT_SPOKE, *caller_says(context, "Gotta go, bye.")],
        [
            LLMContextUserTurnFrame,
            LLMUpdateSettingsFrame,
            LLMContextFrame,
            EndWorkerFrame,
            EndFrame,  # The worker ends the pipeline, behind the reply.
        ],
        send_end_frame=False,
    )
    assert prompts(down) == ["PROMPT goodbye"]


async def test_silence_asks_a_smaller_question_then_goes_quiet():
    gate, context, _ = make_gate(timing=Timing(listen_secs=0.1))
    down = await run(
        gate,
        [
            *AGENT_SPOKE,
            SleepFrame(0.3),  # First silence.
            *AGENT_SPOKE,
            SleepFrame(0.3),  # Second silence.
        ],
        [LLMUpdateSettingsFrame, LLMContextFrame, TTSSpeakFrame],
    )
    assert prompts(down) == ["PROMPT smaller_probe"]
    assert down[2].text == "Take your time."
    # The model is told what it is replying to, and never asked to continue its own turn.
    assert context.get_messages()[-1] == {"role": "developer", "content": talker.SILENCE_NOTE}


async def test_a_reply_asked_for_from_outside_uses_its_cue():
    gate, context, _ = make_gate()
    gate.expect_reply(Cue.RECONNECTED)
    down = await run(
        gate,
        [LLMContextFrame(context=context)],
        [LLMUpdateSettingsFrame, LLMContextFrame],
    )
    assert prompts(down) == ["PROMPT reconnected"]
    assert context.get_messages()[-1]["content"] == talker.RECONNECTED_NOTE


async def test_a_held_reply_is_dropped_when_the_caller_carries_on():
    gate, context, kept = make_gate(timing=Timing(reply_hold_secs=0.2))
    frames = [
        *AGENT_SPOKE,
        *caller_says(context, "Uh, loves."),
        SleepFrame(0.05),
        UserStartedSpeakingFrame(),
        SleepFrame(0.3),
        *caller_says(context, "She loves that he thinks he's a lion at heart."),
        SleepFrame(0.3),
    ]
    down, _ = await run_test(gate, frames_to_send=frames)
    # One reply, for the whole thought. Both pieces are in the conversation.
    assert len([f for f in down if isinstance(f, LLMContextFrame)]) == 1
    assert kept == ["Uh, loves.", "She loves that he thinks he's a lion at heart."]


async def test_a_held_reply_is_made_when_they_stay_quiet():
    gate, context, _ = make_gate(timing=Timing(reply_hold_secs=0.1))
    frames = [*AGENT_SPOKE, *caller_says(context, "The delusion."), SleepFrame(0.3)]
    down, _ = await run_test(gate, frames_to_send=frames)
    assert len([f for f in down if isinstance(f, LLMContextFrame)]) == 1


async def test_the_gate_asks_the_classifier_and_falls_back_when_it_has_no_answer():
    asked = []

    async def classify(agent_said, caller_said, on_hold):
        asked.append((agent_said, caller_said, on_hold))
        return TurnKind.CONFUSED if "hear" in caller_said else None

    context = LLMContext(messages=[QUESTION])
    gate = TurnGate(
        machine=TurnStateMachine(),
        context=context,
        prompt_for=lambda cue: f"PROMPT {cue.value}",
        line_for=talker.line,
        classify=classify,
    )
    frames = [
        *AGENT_SPOKE,
        *caller_says(context, "Did you hear anything of what I said?"),
        SleepFrame(0.05),
        *AGENT_SPOKE,
        *caller_says(context, "I have no idea, honestly."),
        SleepFrame(0.05),
    ]
    down, _ = await run_test(gate, frames_to_send=frames)
    # The classifier's reading, then the phrase lists when it returned nothing.
    assert prompts(down) == ["PROMPT clarify", "PROMPT smaller_probe"]
    assert asked[0] == (QUESTION["content"], "Did you hear anything of what I said?", False)
