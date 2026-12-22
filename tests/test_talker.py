import ast
import pathlib

from phaedrus.core import talker
from phaedrus.core.turn_state import Cue, Line


def test_greeting_discloses_ai_and_transcript_and_asks_the_question():
    g = talker.greeting("Phaedrus")
    assert "an AI" in g and "transcript" in g
    assert g.rstrip().endswith("?")


def test_every_cue_and_line_is_covered():
    for cue in Cue:
        assert "Phaedrus" in talker.system_prompt(talker.Situation(cue=cue))
    for which in Line:
        assert talker.line(which)


def test_fixed_lines_fit_the_word_limit_and_never_point_at_a_screen():
    spoken = [talker.greeting("Phaedrus"), talker.time_is_up("Phaedrus")]
    spoken += [talker.line(w, callbacks_enabled=c) for w in Line for c in (True, False)]
    for text in spoken:
        assert not talker.over_limit(text), text
        for banned in ("tap", "press", "click", "look at", "http"):
            assert banned not in text.lower()


def test_no_callback_offer_until_callbacks_exist():
    off = talker.system_prompt(talker.Situation(callbacks_enabled=False))
    on = talker.system_prompt(talker.Situation(callbacks_enabled=True))
    assert "call them back in five minutes" in on
    assert "call them back in five minutes" not in off


def test_spoken_name():
    assert (
        talker.to_spoken("Hi, this is Phaedrus.", "Phaedrus", "Feedrus") == "Hi, this is Feedrus."
    )
    assert talker.to_spoken("Hi, this is Phaedrus.", "Phaedrus", "") == "Hi, this is Phaedrus."


def test_core_never_imports_a_vendor():
    """The Conversation Relay fallback depends on this (SPEC section 4)."""
    core = pathlib.Path(talker.__file__).parent
    banned = {"pipecat", "twilio", "azure", "anthropic", "fastapi", "asyncpg"}
    for path in core.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                assert name.split(".")[0] not in banned, f"{path.name} imports {name}"
