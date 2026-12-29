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
    assert "call you back in five minutes" in on
    assert "call you back in five minutes" not in off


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


def test_a_reply_stops_at_its_first_question():
    assert talker.one_question("That's off. What stays the same? And why?") == (
        "That's off. What stays the same?"
    )
    assert talker.one_question('He asked "why now?" Then left.') == 'He asked "why now?"'
    assert talker.one_question("No question here.") == "No question here."


def test_a_first_call_is_told_when_to_make_the_offer():
    offer = talker.system_prompt(talker.Situation(callbacks_enabled=True, wrap_up=True))
    assert "call them back in five minutes" in offer.split("Right now:")[1]
    no_calls = talker.system_prompt(talker.Situation(callbacks_enabled=False, wrap_up=True))
    assert "ask if they want to keep" in no_calls.split("Right now:")[1]
    # Never in a lesson, and never over a more urgent note.
    assert "Right now:" not in talker.system_prompt(
        talker.Situation(call="callback", lesson_brief="x", wrap_up=True)
    )
    hold = talker.system_prompt(talker.Situation(cue=Cue.WELCOME_BACK, wrap_up=True))
    assert "free taste" not in hold and "holds up" not in hold


def test_a_known_caller_still_hears_the_disclosure_and_is_given_the_choice():
    g = talker.returning_greeting("Phaedrus", "why bond prices fall when rates rise.")
    assert "AI" in g and "transcript" in g
    assert "why bond prices fall when rates rise. Want to pick that up" in g
    assert g.count("?") == 1


def test_a_lesson_they_phoned_in_for_can_be_swapped_for_a_new_topic():
    phoned = talker.system_prompt(talker.Situation(call="onboarding", lesson_brief="x"))
    assert "they phoned you" in phoned and talker.NEW_TOPIC in phoned
    assert "good time" not in phoned.split("<lesson>")[0].split("Actions:")[0]
    we_called = talker.system_prompt(talker.Situation(call="callback", lesson_brief="x"))
    assert talker.NEW_TOPIC not in we_called and "You phoned them" in we_called
    assert talker.NEW_TOPIC not in [t["name"] for t in talker.tools(60)]


def test_every_cue_has_its_note_and_confusion_gets_an_explanation_not_a_question():
    for cue in Cue:
        assert talker.system_prompt(talker.Situation(cue=cue))
    clarify = talker.system_prompt(talker.Situation(cue=Cue.CLARIFY))
    assert "Right now: They don't follow" in clarify and "you explain yourself" in clarify
    assert "Drop it completely" in talker.system_prompt(talker.Situation(cue=Cue.START_OVER))


def test_a_first_call_stays_on_the_topic_and_offers_early_to_someone_who_wants_to_learn():
    prompt = talker.system_prompt(talker.Situation(callbacks_enabled=True))
    assert "Never ask about them" in prompt and "then go to step 4" in prompt


def test_the_offer_only_counts_when_it_was_said():
    assert talker.makes_the_offer("Want me to put one together and call you back in five?")
    assert not talker.makes_the_offer("Got it. How would you explain how the process works?")


def test_the_talker_teaches_and_answers_and_still_leaves_its_own_question_alone():
    prompt = talker.system_prompt(talker.Situation())
    assert "a conversation, not a quiz" in prompt and "Teach in small pieces" in prompt
    assert "If they ask you something directly, answer it" in prompt
    assert "Don't answer your own question" in prompt
    # The old rule that made every turn a question and nothing else.
    assert "Ask, don't tell" not in prompt and "don't yet" not in prompt


def test_only_words_about_future_calls_count_as_asking_to_stop():
    for said in ("Please stop calling me.", "Don't call me again.", "Take me off your list."):
        assert talker.asks_to_stop_calls(said), said
    for said in ("Let's stop here. Have a good day.", "That's enough for today.", "Bye."):
        assert not talker.asks_to_stop_calls(said), said
    assert talker.affirms("Yes, please.") and not talker.affirms("Let's stop here.")


def test_a_lesson_can_be_rebuilt_around_something_else_when_calls_are_allowed():
    on = talker.system_prompt(talker.Situation(lesson_brief="x", callbacks_enabled=True))
    off = talker.system_prompt(talker.Situation(lesson_brief="x", callbacks_enabled=False))
    assert talker.CHANGE_LESSON in on and talker.CHANGE_LESSON not in off
    names = [t["name"] for t in talker.tools(60, change_lesson=True)]
    assert talker.CHANGE_LESSON in names
