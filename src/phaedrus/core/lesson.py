"""The lesson map and the checks done in code, not by a model (SPEC section 5).

The background job does not write a script. It builds a map: the few ideas that
matter, how they depend on each other, the usual wrong turns, and a question that
exposes each one.
"""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, Field


class Source(BaseModel):
    title: str = Field(..., description="Title of the page or document")
    url: str = Field(..., description="URL that was actually fetched during the build")
    publisher: str = Field(..., description="Who published it, in a form that can be said aloud")


class WrongTurn(BaseModel):
    belief: str = Field(..., description="The mistaken idea, phrased the way a caller would say it")
    why_tempting: str = Field(..., description="Why a reasonable person believes this")
    counter_question: str = Field(
        ..., description="One question whose honest answer breaks the belief"
    )


class Idea(BaseModel):
    id: str = Field(..., description="Short stable slug, unique within the map")
    claim: str = Field(..., description="The idea in one plain spoken sentence")
    depends_on: list[str] = Field(
        ..., description="Ids of ideas that must be solid first; empty if none"
    )
    probe: str = Field(
        ...,
        description="Open question that makes the caller explain this idea; "
        "not answerable yes or no",
    )
    smaller_probe: str = Field(
        ..., description="Easier version of the probe for a stuck or distracted caller"
    )
    solid_looks_like: str = Field(
        ...,
        description="What a caller must express, in any words, to count as understanding this",
    )
    wrong_turns: list[WrongTurn] = Field(
        ..., description="Common misconceptions, most likely first"
    )
    everyday_example: str = Field(
        ..., description="Concrete example that works by ear with no picture"
    )
    source_urls: list[str] = Field(
        ..., description="URLs from the map's sources that support the claim"
    )


class LessonMap(BaseModel):
    topic: str = Field(..., description="Topic as narrowed during onboarding")
    whole_idea: str = Field(
        ..., description="Two-sentence explanation the caller should be able to give at the end"
    )
    ideas: list[Idea] = Field(
        ..., description="Between 3 and 6 ideas, in a sensible teaching order"
    )
    sources: list[Source] = Field(..., description="Every source used to build the map")

    def idea(self, idea_id: str) -> Idea | None:
        return next((i for i in self.ideas if i.id == idea_id), None)


class Understanding(str, Enum):  # noqa: UP042 (as written in the spec)
    untested = "untested"
    shaky = "shaky"
    wrong_turn = "wrong_turn"
    solid = "solid"


class Assessment(BaseModel):
    idea_id: str = Field(..., description="Idea this turn gave evidence about")
    state: Understanding = Field(
        ..., description="State of the caller's understanding after this turn"
    )
    evidence_quote: str = Field(
        ..., description="Exact words from the caller's transcript that justify the state"
    )
    gap: str = Field(
        ..., description="The specific missing or mistaken step; empty string if solid"
    )
    was_told: bool = Field(
        ...,
        description="True if the agent had already stated this idea before the caller said it",
    )
    next_idea_id: str = Field(..., description="Idea the Talker should target next")


class MapBuild(BaseModel):
    """What the map builder returns: the map, and a first read of what the caller already said."""

    map: LessonMap
    baseline: list[Assessment] = Field(
        ...,
        description="One assessment for each idea the caller has already said something "
        "about, each quoting their exact words. Empty if they said nothing relevant.",
    )


class MapError(ValueError):
    """The map can't be used."""


TOLD_NOT_TESTED = "They heard this from us before saying it. Test it again on the next call."

_NOT_WORDS = re.compile(r"[^a-z0-9']+")


def normalize(text: str) -> str:
    """Lowercase, punctuation dropped, single spaces. For comparing quotes with transcripts."""
    return _NOT_WORDS.sub(" ", text.lower().replace("\u2019", "'")).strip()


def said_by_caller(quote: str, caller_words: str) -> bool:
    """True if the quote appears in what the caller said, ignoring case and punctuation."""
    needle = normalize(quote)
    return bool(needle) and f" {needle} " in f" {normalize(caller_words)} "


def validate_map(lesson_map: LessonMap, fetched_urls: set[str]) -> LessonMap:
    """Return the map with everything unsupported removed, or raise `MapError`.

    - A source counts only if its URL was really fetched during the build.
    - An idea left with no source is dropped.
    - Every `depends_on` must resolve, and there must be no cycles.
    """
    sources = [s for s in lesson_map.sources if s.url in fetched_urls]
    kept_urls = {s.url for s in sources}

    ids = [i.id for i in lesson_map.ideas]
    if len(set(ids)) != len(ids):
        raise MapError("two ideas share an id")

    ideas = []
    for idea in lesson_map.ideas:
        urls = [u for u in idea.source_urls if u in kept_urls]
        if urls:
            ideas.append(idea.model_copy(update={"source_urls": urls}))
    if not ideas:
        raise MapError("no idea is backed by a source that was fetched")

    kept_ids = {i.id for i in ideas}
    dropped_ids = set(ids) - kept_ids
    for n, idea in enumerate(ideas):
        unknown = [d for d in idea.depends_on if d not in kept_ids and d not in dropped_ids]
        if unknown:
            raise MapError(f"{idea.id} depends on unknown idea {unknown[0]}")
        ideas[n] = idea.model_copy(
            update={"depends_on": [d for d in idea.depends_on if d in kept_ids]}
        )

    _reject_cycles(ideas)
    return lesson_map.model_copy(update={"ideas": ideas, "sources": sources})


def _reject_cycles(ideas: list[Idea]) -> None:
    depends = {i.id: i.depends_on for i in ideas}
    done: set[str] = set()

    def visit(idea_id: str, path: tuple[str, ...]) -> None:
        if idea_id in path:
            raise MapError(
                "ideas depend on each other in a cycle: " + " > ".join(path + (idea_id,))
            )
        if idea_id in done:
            return
        for dep in depends[idea_id]:
            visit(dep, path + (idea_id,))
        done.add(idea_id)

    for idea_id in depends:
        visit(idea_id, ())


def check_assessment(
    assessment: Assessment, lesson_map: LessonMap, caller_words: str
) -> Assessment | None:
    """Return the assessment if it can be trusted, adjusted where the rules say so.

    - "Untested" means the turn said nothing about any idea ("hang on", small
      talk). There is nothing to keep, and it must not wipe what is already known.
    - Both idea ids must be in the map.
    - The evidence must be words the caller actually said. If not, discard it.
    - An idea can't become solid in the call where the agent told it to them.
      Repeating what you just heard isn't understanding.
    """
    if assessment.state is Understanding.untested:
        return None
    if lesson_map.idea(assessment.idea_id) is None:
        return None
    if lesson_map.idea(assessment.next_idea_id) is None:
        return None
    if not said_by_caller(assessment.evidence_quote, caller_words):
        return None
    if assessment.state is Understanding.solid and assessment.was_told:
        return assessment.model_copy(update={"state": Understanding.shaky, "gap": TOLD_NOT_TESTED})
    return assessment
