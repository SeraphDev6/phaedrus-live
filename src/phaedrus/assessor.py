"""The Assessor: grades what the caller just said. It never speaks, so it has no
reason to be polite. Its verdict steers the Talker's next turn.

Runs off the hot path. If it is late or fails, the call carries on without it.
"""

from __future__ import annotations

from pydantic_ai import Agent, RunUsage
from pydantic_ai.messages import CachePoint
from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.providers.anthropic import AnthropicProvider

from phaedrus.config import Settings
from phaedrus.core.lesson import Assessment, LessonMap

_INSTRUCTIONS = """\
You grade one thing a caller just said on a phone lesson. You are not in the \
conversation and nothing you write is spoken. Be exact, not kind.

You are given the lesson map, the recent conversation, the idea the agent is working \
on, and the caller's latest turn.

Decide:
- idea_id: the idea in the map this turn gives evidence about. Usually the one being \
worked on, unless they were clearly talking about another.
- state: "solid" only if they expressed what the map says counts as understanding it, \
with the mechanism, in any words. Right vocabulary with no mechanism is "shaky". A \
belief that matches one of the map's wrong turns, or any other clear misconception, is \
"wrong_turn". An unusual explanation that is correct is "solid": judge the idea, not \
the phrasing. If the turn says nothing about any idea, use "untested".
- evidence_quote: the caller's exact words from their latest turn that justify the \
state, copied character for character. Never paraphrase and never quote the agent.
- gap: the specific step that is missing or mistaken, in one sentence. Empty if solid.
- was_told: true if the agent had already stated this idea in the conversation before \
the caller said it. Repeating what they just heard is not understanding.
- next_idea_id: stay on this idea unless it is solid. When it is solid, the next idea \
in the map's order that isn't, whose depends_on ideas have been dealt with.

Their words come through speech-to-text on a phone in a car. Read through obvious \
mishearings, but quote the text as it is written."""


def assessor_model(settings: Settings) -> Model:
    return AnthropicModel(
        settings.assessor_model, provider=AnthropicProvider(api_key=settings.anthropic_api_key)
    )


def build_assessor(model: Model) -> Agent[None, Assessment]:
    return Agent(model, output_type=Assessment, instructions=_INSTRUCTIONS)


def _request_parts(
    lesson_map: LessonMap, conversation: list[tuple[str, str]], target_id: str, latest: str
) -> tuple[str, str]:
    """The map, which is the same for every turn of a call, and then the rest."""
    spoken = "\n".join(f"{speaker.upper()}: {text}" for speaker, text in conversation)
    return (
        f"<lesson_map>\n{lesson_map.model_dump_json(indent=1)}\n</lesson_map>\n\n",
        f"<conversation>\n{spoken}\n</conversation>\n\n"
        f"<working_on>{target_id}</working_on>\n\n"
        f"<caller_latest_turn>\n{latest}\n</caller_latest_turn>",
    )


def assessment_request(
    lesson_map: LessonMap, conversation: list[tuple[str, str]], target_id: str, latest: str
) -> str:
    """The Assessor's input. `conversation` is (speaker, text) pairs, oldest first."""
    return "".join(_request_parts(lesson_map, conversation, target_id, latest))


async def assess(
    assessor: Agent[None, Assessment],
    lesson_map: LessonMap,
    conversation: list[tuple[str, str]],
    target_id: str,
    latest: str,
    *,
    usage: RunUsage | None = None,
) -> Assessment:
    """Grade one turn. Tokens used are added to `usage` when given."""
    the_map, the_turn = _request_parts(lesson_map, conversation, target_id, latest)
    # The instructions and the map are cached after the first turn of a call, so
    # later turns pay a tenth of the price for them.
    result = await assessor.run([the_map, CachePoint(), the_turn], usage=usage)
    return result.output
