"""Where a caller stands on a lesson map, and what the Talker is told about it.

Every assessment that passed the checks carries the caller's exact words. Kept
across calls, they are the quotes the Talker can say back: on any idea, from any
call, not only the first.
"""

from __future__ import annotations

from phaedrus.core.lesson import Assessment, Idea, LessonMap, Understanding

_STATE_WORDS = {
    Understanding.untested: "not tested yet",
    Understanding.shaky: "shaky",
    Understanding.wrong_turn: "on a wrong turn",
    Understanding.solid: "solid",
}


class LessonProgress:
    def __init__(
        self,
        lesson_map: LessonMap,
        history: list[Assessment] | None = None,
        *,
        resume_idea_id: str | None = None,
    ):
        """
        Args:
            history: Assessments from earlier calls on this topic, oldest first.
            resume_idea_id: The idea a dropped call was on, to pick up there.
        """
        self.map = lesson_map
        self.states: dict[str, Understanding] = {
            i.id: Understanding.untested for i in lesson_map.ideas
        }
        self._said: dict[str, list[Assessment]] = {i.id: [] for i in lesson_map.ideas}
        # Set when the call is at about 80% of its length.
        self.landing = False
        # The Assessor's read of the caller's latest answer in this call.
        self.latest: Assessment | None = None

        for assessment in history or []:
            self._record(assessment)
        if resume_idea_id and lesson_map.idea(resume_idea_id):
            self.target_id = resume_idea_id
        else:
            self.target_id = self._first_unsettled()

    @property
    def target(self) -> Idea:
        return self.map.idea(self.target_id)

    def apply(self, assessment: Assessment) -> None:
        """Take in a checked assessment of the caller's latest turn."""
        self._record(assessment)
        self.latest = assessment
        self.target_id = assessment.next_idea_id

    def their_words(self, idea_id: str) -> list[Assessment]:
        """What the caller has said about this idea, on any call, newest first."""
        return list(reversed(self._said.get(idea_id, [])))

    def opening(self) -> Assessment | None:
        """Something they said to open a call with: on the target idea and not yet solid, if any."""
        candidates = self.their_words(self.target_id) + [
            a for i in self.map.ideas if i.id != self.target_id for a in self.their_words(i.id)
        ]
        unsettled = [a for a in candidates if a.state is not Understanding.solid]
        return (unsettled or candidates or [None])[0]

    def summary(self) -> tuple[list[str], list[str]]:
        """Claims that are solid, and claims that are still shaky or wrong."""
        solid = [i.claim for i in self.map.ideas if self.states[i.id] is Understanding.solid]
        shaky = [
            i.claim
            for i in self.map.ideas
            if self.states[i.id] in (Understanding.shaky, Understanding.wrong_turn)
        ]
        return solid, shaky

    def brief(self, *, opening: bool = False) -> str:
        """What the Talker needs for its next reply. Shown to the model, never spoken."""
        target = self.target
        lines = [
            f'Lesson map for "{self.map.topic}".',
            f"By the end they should be able to say: {self.map.whole_idea}",
            "",
            "The ideas, in teaching order:",
        ]
        lines += [f"- {i.claim} ({_STATE_WORDS[self.states[i.id]]})" for i in self.map.ideas]
        lines += [
            "",
            f"Working on now: {target.claim}",
            f"- The question that opens it. Ask it once, never again: {target.probe}",
            f"- Easier version if they're stuck: {target.smaller_probe}",
            f"- Counts as understanding it, in any words: {target.solid_looks_like}",
            f"- Example that works by ear: {target.everyday_example}",
        ]
        for turn in target.wrong_turns[:3]:
            lines.append(
                f'- Common wrong turn: "{turn.belief}" Question that breaks it: '
                f"{turn.counter_question}"
            )

        said = self.their_words(self.target_id)[:3]
        if said:
            lines += [
                "",
                "Their own words on this idea, word for word, from this or earlier calls:",
            ]
            lines += [f'- "{a.evidence_quote}"' + (f" Gap: {a.gap}" if a.gap else "") for a in said]

        if opening and (first := self.opening()):
            lines += [
                "",
                f'Open with this, which they said before: "{first.evidence_quote}"'
                + (f" The gap in it: {first.gap}" if first.gap else ""),
            ]

        if self.latest:
            read = _STATE_WORDS[self.latest.state]
            lines += ["", f"Their last answer, as graded: {read}."]
            if self.latest.gap:
                lines.append(f"What's missing: {self.latest.gap}")
            if self.latest.was_told:
                lines.append("You had already told them this, so it doesn't count as theirs yet.")
            if self.latest.state is not Understanding.solid:
                lines.append("It is not solid. Don't call it right.")

        lines += [
            "",
            "When their earlier words bear on the point, say them back exactly, from any "
            "call. Only use quotes given here or visible in the conversation. Never make "
            "one up.",
        ]
        publishers = sorted({s.publisher for s in self.map.sources})
        if publishers:
            lines.append(
                "If they ask where this comes from, you can name: " + ", ".join(publishers) + "."
            )

        if self.landing:
            solid, shaky = self.summary()
            unreached = [
                i.claim for i in self.map.ideas if self.states[i.id] is Understanding.untested
            ]
            if unreached:
                # They can't give back the whole idea when part of it was never covered.
                lines += [
                    "",
                    "Time is nearly up, and part of this was never reached. Don't ask for "
                    "the whole idea. Say plainly what you covered, what is solid and what "
                    "is still shaky, name what you didn't get to, and ask if they want "
                    "another call for the rest.",
                    "Not reached: " + "; ".join(unreached) + ".",
                ]
            else:
                lines += [
                    "",
                    "Time is nearly up. Start landing: ask them for the whole idea in one "
                    "go. After they answer, say plainly what is solid and what is still "
                    "shaky.",
                ]
            lines += [
                "Solid so far: " + ("; ".join(solid) or "nothing yet") + ".",
                "Still shaky: " + ("; ".join(shaky) or "nothing") + ".",
            ]
        return "\n".join(lines)

    def _record(self, assessment: Assessment) -> None:
        if assessment.idea_id not in self.states:
            return  # From an older version of the map.
        self.states[assessment.idea_id] = assessment.state
        self._said[assessment.idea_id].append(assessment)

    def _first_unsettled(self) -> str:
        for idea in self.map.ideas:
            if self.states[idea.id] is not Understanding.solid:
                return idea.id
        return self.map.ideas[0].id
