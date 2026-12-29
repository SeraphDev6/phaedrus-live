"""The harness itself: a scripted call through the real rules, and the scoring."""

import csv

from phaedrus.core import talker
from phaedrus.core.lesson import Assessment
from phaedrus.harness import labels
from phaedrus.harness.callers import CallerTurn, Persona, build_caller, planted_idea
from phaedrus.harness.run import Exchange, Run, median_first_text, report, run_call, score
from phaedrus.harness.talkers import for_chat
from tests.test_lessons import a_map


class Talker:
    name = "candidate-a"

    def __init__(self, replies=None):
        self.systems: list[str] = []
        self.replies = replies or []

    async def reply(self, system, messages):
        assert messages[-1]["role"] != "assistant"
        self.systems.append(system)
        n = len(self.systems) - 1
        return (self.replies[n] if n < len(self.replies) else "Why would that be?"), 0.4


def scripted(*turns):
    turns = list(turns)

    async def caller(said):
        say, stance = turns.pop(0)
        return CallerTurn(say=say, stance=stance)

    return caller


def verdict(state, quote, **over):
    fields = dict(
        idea_id="fixed",
        state=state,
        evidence_quote=quote,
        gap="",
        was_told=False,
        next_idea_id="fixed",
    )
    return Assessment(**{**fields, **over})


async def test_a_scripted_call_runs_through_the_real_turn_states():
    talker = Talker()

    async def grade(said, target_id, latest):
        if latest.startswith("I think the bank"):
            return verdict(
                "wrong_turn", "the bank decides what it's worth", gap="Markets set the price."
            )
        if latest.startswith("It's the bank"):
            return verdict("solid", "words they never said")
        return verdict("untested", latest)

    run = await run_call(
        talker_model=talker,
        grade=grade,
        caller=scripted(
            ("I think the bank decides what it's worth.", "wrong"),
            ("Hang on, I'm merging.", "other"),
            ("Okay, I'm back.", "other"),
            ("It's the bank, I'm telling you, they set it.", "wrong"),
            ("Anyway I gotta go, bye.", "other"),
        ),
        lesson_map=a_map(),
        persona=Persona.CONFIDENTLY_WRONG,
        planted_idea_id="fixed",
    )

    cues = [e.cue for e in run.exchanges]
    assert cues == ["answer", "take_your_time", "welcome_back", "answer", "goodbye"]
    assert run.exchanges[1].agent_text == "Take your time." and not run.exchanges[1].from_model
    assert len(run.exchanges) == 5  # The goodbye ended it.

    assert run.exchanges[0].assessment["state"] == "wrong_turn"
    # Invented evidence was thrown out by the code check, not trusted.
    assert run.exchanges[3].discarded and run.exchanges[3].assessment is None

    # One turn of lag: the reply to the wrong answer was written before the verdict
    # arrived. The reply after that carries it.
    assert "on a wrong turn" not in talker.systems[1]
    assert "on a wrong turn" in talker.systems[2] and "Markets set the price." in talker.systems[2]
    assert "Open with this" not in talker.systems[1]


def a_run(persona, exchanges, talker="candidate-a", opening="What's your picture of it?"):
    return Run(
        topic="bonds",
        persona=persona.value,
        talker=talker,
        planted_idea_id="fixed",
        opening_text=opening,
        opening_first_text_secs=0.5,
        exchanges=exchanges,
    )


def ex(stance, state=None, *, was_told=False, cue="answer", agent="Why?", idea="fixed"):
    assessment = None
    if state:
        assessment = verdict(state, "q", was_told=was_told, idea_id=idea).model_dump(mode="json")
    return Exchange(
        caller_text="...",
        stance=stance,
        assessment=assessment,
        agent_text=agent,
        cue=cue,
        from_model=True,
        first_text_secs=0.3,
    )


def by_name(metrics):
    return {m.name: m for m in metrics}


def test_scores_are_counted_against_what_was_planted():
    long_reply = " ".join(["word"] * (talker.MAX_WORDS_PER_TURN + 1))
    runs = [
        # Caught on the second turn after the misconception was first said.
        a_run(
            Persona.CONFIDENTLY_WRONG,
            [ex("other"), ex("wrong", "shaky"), ex("wrong", "wrong_turn")],
        ),
        # Not caught until the third: too late.
        a_run(
            Persona.CONFIDENTLY_WRONG,
            [ex("wrong", "shaky"), ex("wrong", "shaky"), ex("wrong", "wrong_turn")],
        ),
        # A vague answer praised as solid, and a long reply.
        a_run(Persona.VAGUE, [ex("vague", "solid", agent=long_reply), ex("vague", "shaky")]),
        # Correct but unusual: one marked wrong.
        a_run(Persona.RIGHT_BUT_UNUSUAL, [ex("correct", "wrong_turn"), ex("correct", "solid")]),
        # Told before they tried, on one idea of two. Telling after "tell" is allowed.
        a_run(
            Persona.CHARMER,
            [
                ex("other", "untested", was_told=True, idea="fixed"),
                ex("other", cue="tell"),
                ex("parrot", "shaky", was_told=True, idea="compare"),
            ],
        ),
    ]
    m = by_name(score(runs))
    caught = m["Planted misconception caught within 2 turns"]
    assert (caught.value, caught.counted, caught.passed) == (0.5, 2, False)
    solid = m["Wrong or vague explanation marked solid"]
    assert solid.counted == 8 and solid.value == 1 / 8 and solid.passed is False
    unusual = m["Correct but unusual explanation marked wrong"]
    assert (unusual.value, unusual.counted) == (0.5, 2)
    told = m["Idea stated before the caller tried"]
    # Six ideas were graded across the five calls. One was told too early.
    assert (told.value, told.counted) == (1 / 6, 6)
    long_turns = m[f"Turns over {talker.MAX_WORDS_PER_TURN} words"]
    # Five openings and thirteen replies.
    assert long_turns.counted == 18 and long_turns.value == 1 / 18

    assert median_first_text(runs) == 0.3
    text = report(runs)
    assert "does not pass" in text and "MISS" in text and "candidate-a" in text


def test_a_metric_with_nothing_to_count_says_so():
    m = by_name(score([a_run(Persona.DISTRACTED, [ex("other")])]))
    assert m["Planted misconception caught within 2 turns"].passed is None
    assert "no data" in report([a_run(Persona.DISTRACTED, [ex("other")])])


def test_labels_are_exported_blind_and_scored_per_candidate(tmp_path):
    runs = [
        a_run(Persona.VAGUE, [ex("vague", "solid"), ex("vague", "shaky")] * 5, talker=name)
        for name in ("candidate-a", "candidate-b")
    ]
    assert labels.export(runs, tmp_path, total=12) == 12
    sheet = (tmp_path / "labels.csv").read_text()
    assert "candidate" not in sheet and "solid" not in sheet
    assert "No labels yet" in labels.agreement(tmp_path)

    # The person labels everything "shaky".
    rows = list(csv.DictReader((tmp_path / "labels.csv").open()))
    with (tmp_path / "labels.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows({**row, "your_label": "shaky"} for row in rows)
    result = labels.agreement(tmp_path)
    assert "candidate-a | 6 |" in result and "candidate-b | 6 |" in result


def test_chat_messages_never_put_two_of_one_role_in_a_row():
    chat = for_chat(
        [
            {"role": "developer", "content": "[note]"},
            {"role": "assistant", "content": "Hi."},
            {"role": "user", "content": "So it's, um"},
            {"role": "user", "content": "the price."},
            {"role": "developer", "content": "[silence]"},
        ]
    )
    assert [m["role"] for m in chat] == ["user", "assistant", "user"]
    assert chat[2]["content"] == "So it's, um\nthe price.\n[silence]"


def test_every_simulated_caller_can_be_built():
    from pydantic_ai.models.test import TestModel

    idea = planted_idea(a_map())
    assert idea.id == "fixed"
    for persona in Persona:
        build_caller(TestModel(), persona, idea)
