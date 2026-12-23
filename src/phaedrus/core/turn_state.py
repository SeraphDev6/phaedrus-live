"""Turn states for one call (SPEC section 6).

This is the core of the build, so it is kept free of vendor code, audio and clocks.
The voice pipeline tells the machine what happened and when (a monotonic time in
seconds), and the machine answers with what the agent should do. It also exposes
the next ``deadline``: the caller of this module sleeps until then and calls
``timeout``.

    listening  agent finished, waiting for the caller
    thinking   caller trailed off mid-idea; stay quiet
    stuck      caller doesn't know, or went silent; a smaller question is on offer
    hold       "hang on", "one sec", "I'm merging"; say "Take your time" and wait
    speaking   the agent has the floor

Phrase detection is plain matching on the transcript, on purpose. Add a model only
if matching misses real cases.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class State(StrEnum):
    LISTENING = "listening"
    THINKING = "thinking"
    STUCK = "stuck"
    HOLD = "hold"
    SPEAKING = "speaking"


class Cue(StrEnum):
    """What the Talker should know about the moment it is replying into."""

    ANSWER = "answer"
    SMALLER_PROBE = "smaller_probe"
    TELL = "tell"
    WELCOME_BACK = "welcome_back"
    DISTRACTED = "distracted"
    PICK_UP = "pick_up"
    RECONNECTED = "reconnected"
    GOODBYE = "goodbye"


class Line(StrEnum):
    """Fixed lines the agent says without asking a model."""

    TAKE_YOUR_TIME = "take_your_time"
    CHECK_IN = "check_in"
    HOLD_GOODBYE = "hold_goodbye"
    LOST_THREAD = "lost_thread"
    GLITCH_GOODBYE = "glitch_goodbye"


@dataclass(frozen=True)
class Respond:
    """Let the Talker reply. ``end_call`` hangs up once the reply has been spoken."""

    cue: Cue
    end_call: bool = False


@dataclass(frozen=True)
class Say:
    """Say a fixed line. ``end_call`` hangs up once it has been spoken."""

    line: Line
    end_call: bool = False


@dataclass(frozen=True)
class Ignore:
    """Don't reply. ``forget`` also drops what was heard: it wasn't said to us."""

    forget: bool = False


Action = Respond | Say | Ignore


@dataclass(frozen=True)
class Timing:
    """First guesses. Tune them in an actual car."""

    listen_secs: float = 8.0
    think_secs: float = 12.0
    hold_check_in_secs: float = 60.0
    hold_limit_secs: float = 120.0
    # If the agent was meant to speak and nothing came out, say something rather
    # than leave dead air.
    reply_watchdog_secs: float = 10.0
    # During a hold the caller asked for, speech this long counts as talking to
    # us again even without "okay" or "I'm back".
    hold_resume_min_words: int = 5
    # This many answers in a row of at most `short_answer_words` words reads as
    # distracted.
    distracted_after: int = 3
    short_answer_words: int = 3


_WORD = re.compile(r"[a-z0-9']+")


def words(text: str) -> list[str]:
    """Lowercase words with punctuation dropped. "One sec—I'm merging." -> one sec i'm merging."""
    return _WORD.findall(text.lower().replace("\u2019", "'"))


def _phrases(*phrases: str) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(p.split()) for p in phrases)


def _find(haystack: list[str], needle: tuple[str, ...]) -> int:
    """Index of the first place `needle` appears as whole consecutive words, or -1."""
    n = len(needle)
    for i in range(len(haystack) - n + 1):
        if tuple(haystack[i : i + n]) == needle:
            return i
    return -1


_HOLD = _phrases(
    "hang on",
    "hold on",
    "hold up",
    "hold that thought",
    "one sec",
    "one second",
    "one moment",
    "one minute",
    "just a sec",
    "just a second",
    "just a moment",
    "just a minute",
    "give me a sec",
    "give me a second",
    "give me a minute",
    "give me a moment",
    "gimme a sec",
    "gimme a second",
    "wait a sec",
    "wait a second",
    "wait a minute",
    "i'm merging",
    "im merging",
    "let me merge",
    "merging",
    "bear with me",
    "stand by",
)

_STUCK = _phrases(
    "don't know",
    "dont know",
    "do not know",
    "dunno",
    "no idea",
    "not sure",
    "no clue",
    "beats me",
    "got nothing",
    "can't remember",
    "cant remember",
    "i forget",
    "you tell me",
)

# Words that can surround "I don't know" without turning it into an attempt.
_STUCK_PADDING = frozenset(
    "i i'm im i've ive um uh er hmm oh well so yeah no man sorry really honestly actually "
    "just have a an the at all to be honest it that this answer any even".split()
)

_RETURN = _phrases(
    "okay",
    "ok",
    "alright",
    "all right",
    "i'm back",
    "im back",
    "back",
    "i'm here",
    "im here",
    "go ahead",
    "go on",
    "ready",
    "continue",
    "sorry about that",
    "where were we",
)

_GOODBYE = _phrases(
    "bye",
    "goodbye",
    "good bye",
    "gotta go",
    "got to go",
    "have to go",
    "need to go",
    "talk to you later",
    "talk later",
    "see you",
    "see ya",
    "that's all",
    "i'm done",
    "we're done",
)

_FILLERS = frozenset("um umm uh uhh er erm hmm mm".split())

# A final word that leaves the sentence hanging.
_DANGLING = frozenset(
    "so and but because cause or if when then which since although the a an is it's are was "
    "of with".split()
)
_DANGLING_PAIRS = _phrases("it's like", "is like", "kind of", "sort of", "i mean", "you know")


def is_hold(heard: list[str]) -> bool:
    """The caller asked us to wait."""
    if not heard:
        return False
    if len(heard) <= 2 and "wait" in heard:
        return True
    for phrase in _HOLD:
        at = _find(heard, phrase)
        if at < 0:
            continue
        end = at + len(phrase)
        # "You hang on to the bond" is an explanation, not a request.
        if phrase in (("hang", "on"), ("hold", "on")) and heard[end : end + 1] == ["to"]:
            continue
        # Short turns, or a longer one that ends by asking for a moment.
        if len(heard) <= 8 or end >= len(heard) - 3:
            return True
    return False


def is_stuck(heard: list[str]) -> bool:
    """The caller said they don't know, without also having a go at it."""
    for phrase in _STUCK:
        at = _find(heard, phrase)
        if at < 0:
            continue
        rest = heard[:at] + heard[at + len(phrase) :]
        if sum(1 for w in rest if w not in _STUCK_PADDING) <= 1:
            return True
    return False


def trails_off(heard: list[str]) -> bool:
    """The caller stopped mid-idea: "so it's... um..."."""
    if not heard:
        return False
    if all(w in _FILLERS for w in heard):
        return True
    if heard[-1] in _FILLERS or heard[-1] in _DANGLING:
        return True
    return any(tuple(heard[-len(p) :]) == p for p in _DANGLING_PAIRS)


def is_return(heard: list[str]) -> bool:
    """The caller is back from a hold."""
    return len(heard) <= 6 and any(_find(heard, p) >= 0 for p in _RETURN)


def is_goodbye(heard: list[str]) -> bool:
    """The caller is leaving."""
    return len(heard) <= 10 and any(_find(heard, p) >= 0 for p in _GOODBYE)


class TurnStateMachine:
    """Decides what the agent does at each turn boundary and each silence."""

    def __init__(self, timing: Timing | None = None):
        self.timing = timing or Timing()
        # A call opens with the agent's greeting.
        self.state = State.SPEAKING
        self._deadline: float | None = None
        # The state to wait in once the agent stops talking.
        self._wait_state = State.LISTENING
        self._caller_talking = False
        self._hold_started = 0.0
        self._hold_requested = False
        self._hold_checked_in = False
        self._short_streak = 0
        self._watchdog_fired = False

    @property
    def deadline(self) -> float | None:
        """When to call ``timeout`` if nothing else happens first."""
        return self._deadline

    # --- what the pipeline reports -------------------------------------------------

    def agent_started_speaking(self, now: float) -> None:
        self._watchdog_fired = False
        if self.state is State.HOLD:
            return  # "Take your time" and the check-in are part of the hold.
        self.state = State.SPEAKING
        self._deadline = None

    def agent_stopped_speaking(self, now: float) -> None:
        if self.state is not State.SPEAKING:
            return
        self.state = self._wait_state
        self._deadline = None if self._caller_talking else now + self.timing.listen_secs

    def caller_started_speaking(self, now: float) -> None:
        self._caller_talking = True
        if self.state in (State.LISTENING, State.STUCK, State.THINKING):
            self._deadline = None  # Their turn end decides what happens next.

    def reply_expected(self, now: float) -> None:
        """Something outside this machine asked the Talker to speak."""
        if self.state is State.HOLD:
            self._leave_hold()
        self._wait_state = State.LISTENING
        self._expect_speech(now)

    def caller_turn(self, text: str, now: float) -> Action:
        """The caller finished a turn. ``text`` is what speech-to-text heard."""
        self._caller_talking = False
        heard = words(text)

        if not heard:
            return self._nothing_heard(now)

        if self.state is State.HOLD:
            return self._turn_during_hold(heard, now)

        if is_goodbye(heard):
            self._wait_state = State.LISTENING
            self._expect_speech(now)
            return Respond(Cue.GOODBYE, end_call=True)

        if is_hold(heard):
            return self._enter_hold(now, requested=True)

        if is_stuck(heard):
            # A second "I don't know" after the smaller question: stop asking and
            # give the example, then the idea.
            already_offered = self._wait_state is State.STUCK
            self._wait_state = State.LISTENING if already_offered else State.STUCK
            self._expect_speech(now)
            return Respond(Cue.TELL if already_offered else Cue.SMALLER_PROBE)

        if trails_off(heard):
            self.state = State.THINKING
            self._deadline = now + self.timing.think_secs
            return Ignore()

        self._wait_state = State.LISTENING
        self._expect_speech(now)
        if len(heard) <= self.timing.short_answer_words:
            self._short_streak += 1
        else:
            self._short_streak = 0
        if self._short_streak >= self.timing.distracted_after:
            self._short_streak = 0
            return Respond(Cue.DISTRACTED)
        return Respond(Cue.ANSWER)

    def timeout(self, now: float) -> Action | None:
        """The deadline passed. Returns what to do, or None if it isn't due."""
        if self._deadline is None or now < self._deadline:
            return None

        if self.state is State.SPEAKING:
            # The agent was meant to speak and didn't.
            if self._watchdog_fired:
                self._deadline = None
                return Say(Line.GLITCH_GOODBYE, end_call=True)
            self._watchdog_fired = True
            self._deadline = now + self.timing.reply_watchdog_secs
            return Say(Line.LOST_THREAD)

        if self.state in (State.LISTENING, State.THINKING):
            self._wait_state = State.STUCK
            self._expect_speech(now)
            return Respond(Cue.SMALLER_PROBE)

        if self.state is State.STUCK:
            # Second silence in a row. Stop prompting.
            return self._enter_hold(now, requested=False)

        # Hold.
        if not self._hold_checked_in:
            self._hold_checked_in = True
            self._deadline = self._hold_started + self.timing.hold_limit_secs
            return Say(Line.CHECK_IN)
        self._deadline = None
        return Say(Line.HOLD_GOODBYE, end_call=True)

    # --- internals -----------------------------------------------------------------

    def _expect_speech(self, now: float) -> None:
        self.state = State.SPEAKING
        self._deadline = now + self.timing.reply_watchdog_secs

    def _nothing_heard(self, now: float) -> Action:
        """Voice activity with no words: a cough, a door, the road."""
        if self.state in (State.LISTENING, State.STUCK):
            self._deadline = now + self.timing.listen_secs
        elif self.state is State.THINKING:
            self._deadline = now + self.timing.think_secs
        return Ignore()

    def _enter_hold(self, now: float, *, requested: bool) -> Action:
        self.state = State.HOLD
        self._hold_started = now
        self._hold_requested = requested
        self._hold_checked_in = False
        self._deadline = now + self.timing.hold_check_in_secs
        return Say(Line.TAKE_YOUR_TIME)

    def _leave_hold(self) -> None:
        self._hold_checked_in = False
        self._hold_requested = False

    def _turn_during_hold(self, heard: list[str], now: float) -> Action:
        if is_hold(heard):
            return Ignore()  # "Hang on" again. Already waiting.

        if is_goodbye(heard):
            self._leave_hold()
            self._wait_state = State.LISTENING
            self._expect_speech(now)
            return Respond(Cue.GOODBYE, end_call=True)

        if not self._hold_requested:
            # We went quiet because they did. Anything they say now is for us.
            self._leave_hold()
            self._wait_state = State.LISTENING
            self._expect_speech(now)
            return Respond(Cue.ANSWER)

        if is_return(heard) or len(heard) >= self.timing.hold_resume_min_words:
            self._leave_hold()
            self._wait_state = State.LISTENING
            self._expect_speech(now)
            return Respond(Cue.WELCOME_BACK)

        # Noise, or a word to a passenger. Not a turn.
        return Ignore(forget=True)
