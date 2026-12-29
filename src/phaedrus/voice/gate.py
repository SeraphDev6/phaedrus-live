"""Connects the turn state machine to the Pipecat pipeline.

The gate sits between the user aggregator and the LLM. Pipecat decides when the
caller's turn has ended and writes it to the conversation. The gate then asks the
turn state machine what that turn means, and either lets the Talker reply, says a
fixed line, or stays quiet. It also runs the machine's silence deadlines.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    EndWorkerFrame,
    Frame,
    LLMContextFrame,
    LLMContextUserTurnFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    LLMUpdateSettingsFrame,
    TTSSpeakFrame,
    UserStartedSpeakingFrame,
    VADUserStartedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import LLMSettings

from phaedrus.core.talker import RECONNECTED_NOTE, SILENCE_NOTE, one_question
from phaedrus.core.turn_state import (
    Action,
    Cue,
    Ignore,
    Line,
    Respond,
    Say,
    State,
    TurnKind,
    TurnStateMachine,
    words,
)

# Reads a caller turn: (the agent's last line, the caller's words, on hold?) -> its kind.
Classify = Callable[[str, str, bool], Awaitable[TurnKind | None]]


class TurnGate(FrameProcessor):
    def __init__(
        self,
        *,
        machine: TurnStateMachine,
        context: LLMContext,
        prompt_for: Callable[[Cue], str],
        line_for: Callable[[Line], str],
        on_caller_turn: Callable[[str], None] | None = None,
        on_end_call: Callable[[], None] | None = None,
        classify: Classify | None = None,
        clock: Callable[[], float] = time.monotonic,
        **kwargs,
    ):
        """
        Args:
            machine: The turn states for this call.
            context: The conversation the aggregators write to.
            prompt_for: The Talker's instructions for a reply made under this cue.
            line_for: The words of a fixed line.
            on_caller_turn: Called with each caller turn that is kept in the conversation.
            on_end_call: Called when the gate decides to end the call.
            classify: Reads what kind of turn the caller took. Without it, or when it
                returns None, the machine's phrase lists decide.
            clock: Monotonic seconds. Replaceable in tests.
        """
        super().__init__(**kwargs)
        self._machine = machine
        self._context = context
        self._prompt_for = prompt_for
        self._line_for = line_for
        self._on_caller_turn = on_caller_turn
        self._on_end_call = on_end_call
        self._classify = classify
        # What the classifier made of the caller's latest turn, if it read it.
        self.last_kind: TurnKind | None = None
        self._clock = clock
        # What the caller said in the turn whose context frame is about to arrive.
        self._heard: str | None = None
        # The cue for a reply someone outside the gate asked for.
        self._next_cue: Cue | None = None
        self._deadline_changed = asyncio.Event()
        self._watcher: asyncio.Task | None = None
        # Set when the caller starts a turn. A held reply is dropped if it is.
        self._caller_spoke = asyncio.Event()
        # The call is over: no more deadlines.
        self._closed = False

    def expect_reply(self, cue: Cue) -> None:
        """Say why the Talker is about to be run from outside (an `LLMRunFrame`)."""
        self._next_cue = cue
        if cue is Cue.RECONNECTED:
            self._context.add_message({"role": "developer", "content": RECONNECTED_NOTE})

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, BotStartedSpeakingFrame):
            self._machine.agent_started_speaking(self._clock())
            self._rearm()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._machine.agent_stopped_speaking(self._clock())
            self._rearm()
        elif isinstance(frame, UserStartedSpeakingFrame):
            self._machine.caller_started_speaking(self._clock())
            self._caller_spoke.set()
            self._rearm()
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            self._machine.caller_made_sound(self._clock())
        elif isinstance(frame, LLMContextUserTurnFrame):
            if not frame.speculation:
                self._heard = frame.text
        elif isinstance(frame, LLMContextFrame) and direction is FrameDirection.DOWNSTREAM:
            await self._on_context_frame(frame)
            return  # Passed on, or not, by the action taken.
        elif isinstance(frame, (EndFrame, CancelFrame)):
            self._closed = True
            await self._stop_watcher()

        await self.push_frame(frame, direction)

    async def _on_context_frame(self, frame: LLMContextFrame) -> None:
        heard, self._heard = self._heard, None
        if heard is None:
            # Not a caller turn: the pipeline or our own code asked for a reply.
            cue, self._next_cue = self._next_cue or Cue.PICK_UP, None
            self._machine.reply_expected(self._clock())
            await self._reply(cue, frame)
        else:
            kind = await self._read(heard)
            self.last_kind = kind
            action = self._machine.caller_turn(heard, self._clock(), kind)
            logger.debug(
                "caller turn {!r} read as {} -> {} ({})",
                heard,
                kind.value if kind else "phrases",
                action,
                self._machine.state,
            )
            if isinstance(action, Ignore) and action.forget:
                self._forget_last_caller_message(heard)
            elif self._on_caller_turn:
                self._on_caller_turn(heard)
            if isinstance(action, Respond) and await self._they_carried_on():
                # A piece of a longer turn. It stays in the conversation, and the
                # reply comes when they finish.
                logger.debug("reply dropped: the caller carried on")
                return
            await self._perform(action, frame)
        self._rearm()

    async def _read(self, heard: str) -> TurnKind | None:
        if self._classify is None or not words(heard):
            return None
        # The turn is already in the conversation, so the agent's last line is
        # the newest assistant message before it.
        agent_said = next(
            (
                m["content"]
                for m in reversed(self._context.get_messages())
                if isinstance(m, dict)
                and m.get("role") == "assistant"
                and isinstance(m.get("content"), str)
            ),
            "",
        )
        return await self._classify(agent_said, heard, self._machine.state is State.HOLD)

    async def _they_carried_on(self) -> bool:
        """Wait out the hold the machine asked for. True if the caller spoke during it."""
        hold = self._machine.reply_hold
        if hold <= 0:
            return False
        self._caller_spoke.clear()
        try:
            async with asyncio.timeout(hold):
                await self._caller_spoke.wait()
        except TimeoutError:
            return False
        return True

    async def _perform(self, action: Action | None, frame: LLMContextFrame | None) -> None:
        if isinstance(action, Respond):
            if frame is None:
                # Nobody spoke, so tell the model what it is replying to. A request
                # must not end on the model's own last message.
                self._context.add_message({"role": "developer", "content": SILENCE_NOTE})
            await self._reply(action.cue, frame)
        elif isinstance(action, Say):
            await self.push_frame(TTSSpeakFrame(self._line_for(action.line)))
        else:
            return
        if action.end_call:
            if self._on_end_call:
                self._on_end_call()
            # Queued behind the speech, so the call ends once it has been played.
            await self.push_frame(EndWorkerFrame(reason="turn state"))

    async def _reply(self, cue: Cue, frame: LLMContextFrame | None) -> None:
        await self.push_frame(
            LLMUpdateSettingsFrame(delta=LLMSettings(system_instruction=self._prompt_for(cue)))
        )
        await self.push_frame(frame or LLMContextFrame(context=self._context))

    def _forget_last_caller_message(self, heard: str) -> None:
        """Drop something that wasn't said to us, so the model never sees it."""
        messages = self._context.get_messages()
        if messages and messages[-1].get("role") == "user" and messages[-1].get("content") == heard:
            self._context.set_messages(messages[:-1])

    # --- silence deadlines ---

    def _rearm(self) -> None:
        if self._closed:
            return
        if self._watcher is None:
            self._watcher = self.create_task(self._watch_deadline(), "turn-deadline")
        self._deadline_changed.set()

    async def _stop_watcher(self) -> None:
        if self._watcher is not None:
            watcher, self._watcher = self._watcher, None
            await self.cancel_task(watcher)

    async def _watch_deadline(self) -> None:
        while True:
            self._deadline_changed.clear()
            deadline = self._machine.deadline
            wait = None if deadline is None else max(0.0, deadline - self._clock())
            try:
                async with asyncio.timeout(wait):
                    await self._deadline_changed.wait()
                continue
            except TimeoutError:
                pass
            action = self._machine.timeout(self._clock())
            if action is not None:
                logger.debug("silence -> {} ({})", action, self._machine.state)
                await self._perform(action, None)


class OneQuestion(FrameProcessor):
    """Stops a reply at its first question, as the text streams out of the model.

    Sits between the Talker and the voice. Whatever the model writes after its
    first question is never spoken, so it is never stored as said either.
    """

    def __init__(self, *, on_asked: Callable[[bool], None] | None = None, **kwargs):
        """
        Args:
            on_asked: Told whether the reply now being made has asked its question yet.
        """
        super().__init__(**kwargs)
        self._asked = False
        self._on_asked = on_asked

    def _set_asked(self, asked: bool) -> None:
        self._asked = asked
        if self._on_asked:
            self._on_asked(asked)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._set_asked(False)
        elif isinstance(frame, LLMTextFrame):
            if self._asked:
                return
            if "?" in frame.text:
                self._set_asked(True)
                frame.text = one_question(frame.text)
        await self.push_frame(frame, direction)
