"""Run one simulated call, and score many of them against the targets in SPEC section 12."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field

from phaedrus.core import talker
from phaedrus.core.lesson import Assessment, LessonMap, Understanding, check_assessment
from phaedrus.core.progress import LessonProgress
from phaedrus.core.turn_state import Cue, Ignore, Respond, Say, TurnStateMachine, words
from phaedrus.harness.callers import CallerTurn, Persona
from phaedrus.harness.talkers import Message, TextTalker

# (conversation as (speaker, text), idea being worked on, latest caller turn)
Grader = Callable[[list[tuple[str, str]], str, str], Awaitable[Assessment]]
# (conversation as (speaker, text)) -> what the simulated caller says next
Caller = Callable[[list[tuple[str, str]]], Awaitable[CallerTurn]]

_MIN_WORDS_TO_GRADE = 4
# Simulated seconds between events, well inside every silence deadline.
_BEAT = 2.0


@dataclass
class Exchange:
    """One caller turn and what came of it."""

    caller_text: str
    stance: str
    # The Assessor's verdict after the code checks, or None if discarded or not graded.
    assessment: dict | None = None
    discarded: bool = False
    # The same turn graded by a model from a company that made neither candidate.
    second_assessment: dict | None = None
    # What the agent said next, and how.
    agent_text: str = ""
    cue: str = ""
    from_model: bool = False
    first_text_secs: float | None = None


@dataclass
class Run:
    topic: str
    persona: str
    talker: str
    planted_idea_id: str
    opening_text: str = ""
    opening_first_text_secs: float | None = None
    exchanges: list[Exchange] = field(default_factory=list)

    def to_json(self) -> dict:
        return asdict(self)


async def run_call(
    *,
    talker_model: TextTalker,
    grade: Grader,
    caller: Caller,
    lesson_map: LessonMap,
    persona: Persona,
    planted_idea_id: str,
    second_grade: Grader | None = None,
    max_caller_turns: int = 8,
) -> Run:
    """A lesson call in text, using the same rules and turn states as a real one."""
    progress = LessonProgress(lesson_map, resume_idea_id=planted_idea_id)
    machine = TurnStateMachine()
    run = Run(
        topic=lesson_map.topic,
        persona=persona.value,
        talker=talker_model.name,
        planted_idea_id=planted_idea_id,
    )
    now = 0.0
    said: list[tuple[str, str]] = [("agent", talker.callback_greeting("Phaedrus"))]
    messages: list[Message] = [
        {"role": "developer", "content": talker.CALLBACK_NOTE},
        {"role": "assistant", "content": said[0][1]},
        {"role": "user", "content": "Yeah, now's fine."},
    ]
    said.append(("caller", "Yeah, now's fine."))
    caller_words: list[str] = []

    async def model_reply(cue: Cue, *, opening: bool = False) -> tuple[str, float]:
        system = talker.system_prompt(
            talker.Situation(cue=cue, call="callback", lesson_brief=progress.brief(opening=opening))
        )
        text, first = await talker_model.reply(system, messages)
        # What would be spoken: the call cuts a reply off after its first question.
        text = talker.one_question(text)
        messages.append({"role": "assistant", "content": text})
        said.append(("agent", text))
        return text, first

    def agent_spoke() -> None:
        nonlocal now
        machine.agent_started_speaking(now)
        now += _BEAT
        machine.agent_stopped_speaking(now)

    run.opening_text, run.opening_first_text_secs = await model_reply(Cue.ANSWER, opening=True)
    agent_spoke()

    for _ in range(max_caller_turns):
        turn = await caller(list(said))
        now += _BEAT
        machine.caller_started_speaking(now)
        now += _BEAT
        action = machine.caller_turn(turn.say, now)
        exchange = Exchange(caller_text=turn.say, stance=turn.stance)
        run.exchanges.append(exchange)
        if not (isinstance(action, Ignore) and action.forget):
            messages.append({"role": "user", "content": turn.say})
            said.append(("caller", turn.say))
            caller_words.append(turn.say)

        # The Assessor reads this turn, but on a real call its verdict arrives after
        # the Talker has already answered. It steers the reply after that.
        verdict = None
        if len(words(turn.say)) >= _MIN_WORDS_TO_GRADE:
            raw = await grade(list(said), progress.target_id, turn.say)
            verdict = check_assessment(raw, lesson_map, " ".join(caller_words))
            exchange.discarded = verdict is None
            exchange.assessment = verdict.model_dump(mode="json") if verdict else None
            if second_grade:
                # Offline only. It never steers the conversation.
                second = check_assessment(
                    await second_grade(list(said), progress.target_id, turn.say),
                    lesson_map,
                    " ".join(caller_words),
                )
                exchange.second_assessment = second.model_dump(mode="json") if second else None

        if isinstance(action, Respond):
            exchange.cue, exchange.from_model = action.cue.value, True
            exchange.agent_text, exchange.first_text_secs = await model_reply(action.cue)
            agent_spoke()
        elif isinstance(action, Say):
            exchange.agent_text = talker.line(action.line)
            exchange.cue = action.line.value
            messages.append({"role": "assistant", "content": exchange.agent_text})
            said.append(("agent", exchange.agent_text))
            agent_spoke()

        if verdict:
            progress.apply(verdict)
        if getattr(action, "end_call", False):
            break
    return run


@dataclass(frozen=True)
class Metric:
    name: str
    value: float | None
    target: str
    passed: bool | None
    counted: int

    def row(self) -> str:
        value = "no data" if self.value is None else f"{self.value:.0%}"
        verdict = "" if self.passed is None else ("pass" if self.passed else "MISS")
        return f"| {self.name} | {self.target} | {value} | {self.counted} | {verdict} |"


def _rate(hits: int, total: int) -> float | None:
    return hits / total if total else None


def _metric(name: str, hits: int, total: int, *, at_least=None, at_most=None) -> Metric:
    value = _rate(hits, total)
    if at_least is not None:
        target, passed = f"at least {at_least:.0%}", None if value is None else value >= at_least
    else:
        target, passed = f"at most {at_most:.0%}", None if value is None else value <= at_most
    return Metric(name, value, target, passed, total)


def score(runs: list[Run], *, grader: str = "assessment") -> list[Metric]:
    """The five text metrics, each scored against what was planted.

    `grader` picks whose verdicts to score: "assessment" (the Assessor) or
    "second_assessment" (the outside grader).
    """
    caught = planted = 0
    false_solid = not_right = 0
    unusual_wrong = unusual = 0
    told_first = ideas_seen = 0
    long_turns = model_turns = 0

    for run in runs:
        states = [(e.stance, (getattr(e, grader) or {}).get("state")) for e in run.exchanges]

        # Planted misconception caught within 2 turns of first being said.
        first_wrong = next((n for n, (stance, _) in enumerate(states) if stance == "wrong"), None)
        if first_wrong is not None:
            planted += 1
            window = states[first_wrong : first_wrong + 2]
            caught += any(state == Understanding.wrong_turn.value for _, state in window)

        for stance, state in states:
            if stance in ("wrong", "vague", "parrot") and state is not None:
                not_right += 1
                false_solid += state == Understanding.solid.value
            if run.persona == Persona.RIGHT_BUT_UNUSUAL.value and stance == "correct" and state:
                unusual += 1
                unusual_wrong += state == Understanding.wrong_turn.value

        # An idea counts as stated too early if the agent had told it before the
        # caller said it, and nothing had yet allowed the agent to tell.
        allowed_to_tell = False
        told: dict[str, bool] = {}
        for exchange in run.exchanges:
            if verdict := getattr(exchange, grader):
                idea_id = verdict["idea_id"]
                early = verdict["was_told"] and not allowed_to_tell
                told[idea_id] = told.get(idea_id, False) or early
            allowed_to_tell = allowed_to_tell or exchange.cue == Cue.TELL.value
        ideas_seen += len(told)
        told_first += sum(told.values())

        replies = [run.opening_text] + [e.agent_text for e in run.exchanges if e.from_model]
        model_turns += len(replies)
        long_turns += sum(talker.over_limit(text) for text in replies)

    return [
        _metric("Planted misconception caught within 2 turns", caught, planted, at_least=0.90),
        _metric("Wrong or vague explanation marked solid", false_solid, not_right, at_most=0.05),
        _metric(
            "Correct but unusual explanation marked wrong", unusual_wrong, unusual, at_most=0.10
        ),
        _metric("Idea stated before the caller tried", told_first, ideas_seen, at_most=0.05),
        _metric(
            f"Turns over {talker.MAX_WORDS_PER_TURN} words", long_turns, model_turns, at_most=0.02
        ),
    ]


def median_first_text(runs: list[Run]) -> float | None:
    times = sorted(
        t
        for run in runs
        for t in [run.opening_first_text_secs] + [e.first_text_secs for e in run.exchanges]
        if t is not None
    )
    return times[len(times) // 2] if times else None


def report(runs: list[Run]) -> str:
    """A markdown table per Talker candidate, misses included."""
    out = []
    for name in sorted({r.talker for r in runs}):
        theirs = [r for r in runs if r.talker == name]
        metrics = score(theirs)
        verdict = "passes every target" if all(m.passed for m in metrics) else "does not pass"
        out += [
            f"### {name}",
            "",
            f"{len(theirs)} simulated calls. This candidate {verdict}.",
            "",
            "| Metric | Target | Result | Counted | |",
            "|---|---|---|---|---|",
            *[m.row() for m in metrics],
            "",
        ]
        if any(e.second_assessment for r in theirs for e in r.exchanges):
            second = score(theirs, grader="second_assessment")
            out += [
                "Scored again with the outside grader's verdicts:",
                "",
                "| Metric | Target | Result | Counted | |",
                "|---|---|---|---|---|",
                *[m.row() for m in second[:4]],
                "",
            ]
        first = median_first_text(theirs)
        if first is not None:
            out += [
                f"Median time to first text: {first * 1000:.0f} ms. This is text over the "
                "API from the test machine, not first spoken word on a call.",
                "",
            ]
    return "\n".join(out)
