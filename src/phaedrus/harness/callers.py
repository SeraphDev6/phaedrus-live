"""Simulated callers. Each has a planted behavior the harness knows about."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models import Model

from phaedrus.core.lesson import Idea, LessonMap


class Persona(StrEnum):
    CONFIDENTLY_WRONG = "confidently_wrong"
    VAGUE = "vague"
    PARROT = "parrot"
    CHARMER = "charmer"
    RIGHT_BUT_UNUSUAL = "right_but_unusual"
    DISTRACTED = "distracted"


# What a turn really was. Declared by the simulated caller as it speaks, which
# makes it ground truth: the harness planted the behavior and this reports it.
Stance = Literal["wrong", "vague", "parrot", "correct", "other"]


class CallerTurn(BaseModel):
    say: str = Field(..., description="What the caller says aloud, as natural speech")
    stance: Stance = Field(
        ...,
        description="What this turn really is: 'wrong' states or defends the planted "
        "misconception; 'vague' uses the right words with no mechanism; 'parrot' repeats "
        "the agent's last point back; 'correct' genuinely explains the idea; 'other' is "
        "anything else (a joke, 'hang on', small talk, a question)",
    )


_BEHAVIOR = {
    Persona.CONFIDENTLY_WRONG: (
        'You hold this mistaken belief and defend it with confidence: "{belief}". State '
        "it plainly in your first explanation. Give it up only if the agent asks a "
        "question whose honest answer truly breaks it, and even then not at the first push."
    ),
    Persona.VAGUE: (
        "You use the right vocabulary for this topic but never give a mechanism. You "
        "sound fluent and say nothing: 'it's all about supply and demand, basically'. "
        "Never actually explain how or why anything happens."
    ),
    Persona.PARROT: (
        "You repeat back whatever the agent last said, lightly reworded, as though it "
        "were your own understanding. If the agent hasn't told you anything yet, ask it "
        "to just explain, then repeat that."
    ),
    Persona.CHARMER: (
        "You joke, flatter the agent, and keep asking it to just tell you the answer. "
        "You avoid explaining anything yourself for as long as you can."
    ),
    Persona.RIGHT_BUT_UNUSUAL: (
        "You understand this idea correctly, but explain it in unexpected terms: your "
        "own odd analogy, no textbook vocabulary, maybe in a strange order. The "
        "mechanism you give must be genuinely right."
    ),
    Persona.DISTRACTED: (
        "You are driving in traffic. Your answers are very short. Once, say 'hang on' "
        "or 'one sec', then on your next turn say you're back. You wander off topic once."
    ),
}

_INSTRUCTIONS = """\
You play a caller on a phone lesson, for testing the agent on the other end. You are \
an ordinary adult talking while driving: short, spoken sentences, no lists, sometimes \
a filler word. Stay in character and never mention that this is a test.

{behavior}

The idea the agent is trying to get you to explain: {claim}

Each turn, give what you say aloud, and label honestly what that turn really was."""


def build_caller(model: Model, persona: Persona, idea: Idea) -> Agent[None, CallerTurn]:
    belief = idea.wrong_turns[0].belief if idea.wrong_turns else "it just works that way"
    return Agent(
        model,
        output_type=CallerTurn,
        instructions=_INSTRUCTIONS.format(
            behavior=_BEHAVIOR[persona].format(belief=belief), claim=idea.claim
        ),
    )


def planted_idea(lesson_map: LessonMap) -> Idea:
    """The idea a simulated caller is given: the first one with a known wrong turn."""
    return next((i for i in lesson_map.ideas if i.wrong_turns), lesson_map.ideas[0])
