import pytest

from phaedrus.core.turn_state import (
    Cue,
    Ignore,
    Line,
    Respond,
    Say,
    State,
    TurnStateMachine,
    is_goodbye,
    is_hold,
    is_return,
    is_stuck,
    trails_off,
    words,
)


def listening(now: float = 0.0) -> TurnStateMachine:
    """A machine whose greeting has just finished."""
    m = TurnStateMachine()
    m.agent_started_speaking(now)
    m.agent_stopped_speaking(now)
    return m


def speak(m: TurnStateMachine, start: float, end: float) -> None:
    m.agent_started_speaking(start)
    m.agent_stopped_speaking(end)


# --- phrase matching ---------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Hang on.",
        "one sec",
        "Oh, hold on, hold on.",
        "I'm merging",
        "Sorry, just a second.",
        "wait",
        "Oh wait.",
        "Give me a minute, there's a truck.",
        "So the bank lends it out and then, hang on one sec.",
    ],
)
def test_hold_phrases(text):
    assert is_hold(words(text))


@pytest.mark.parametrize(
    "text",
    [
        "You hold on to the bond until it matures.",
        "Wait, I think I get it, the price falls.",
        "The companies are merging their supply chains to cut costs across every region.",
        "It takes about one second for the signal to get there and back, which is why it lags.",
        "",
    ],
)
def test_not_hold_phrases(text):
    assert not is_hold(words(text))


@pytest.mark.parametrize(
    "text",
    ["I don't know.", "Um, honestly no idea.", "I'm not sure, sorry.", "Dunno", "You tell me."],
)
def test_stuck_phrases(text):
    assert is_stuck(words(text))


@pytest.mark.parametrize(
    "text",
    [
        "I don't know, maybe because the banks need reserves?",
        "I'm not sure but I think the price goes down when rates go up.",
        "They know more than they let on.",
    ],
)
def test_a_guess_is_not_stuck(text):
    assert not is_stuck(words(text))


@pytest.mark.parametrize(
    "text", ["So it's, um.", "Uh.", "It goes up because", "Well it's kind of", "And then the"]
)
def test_trailing_off(text):
    assert trails_off(words(text))


@pytest.mark.parametrize(
    "text", ["The price goes down.", "Because rates went up, the old bond is worth less."]
)
def test_finished_thoughts(text):
    assert not trails_off(words(text))


def test_return_and_goodbye():
    assert is_return(words("Okay, I'm back."))
    assert not is_return(words("back when I was a kid we had a paper route and it paid nothing"))
    assert is_goodbye(words("Alright, gotta go, bye."))
    assert not is_goodbye(words("So you buy the bond and hold it"))


# --- listening -----------------------------------------------------------------------


def test_a_normal_answer_gets_a_reply():
    m = listening()
    assert m.state is State.LISTENING
    assert m.deadline == 8.0
    m.caller_started_speaking(2.0)
    assert m.deadline is None
    assert m.caller_turn("I think the price of the old bond falls.", 5.0) == Respond(Cue.ANSWER)
    assert m.state is State.SPEAKING


def test_silence_offers_a_smaller_question_then_holds():
    m = listening()
    assert m.timeout(7.9) is None
    assert m.timeout(8.0) == Respond(Cue.SMALLER_PROBE)
    speak(m, 9.0, 12.0)
    assert m.state is State.STUCK
    assert m.deadline == 20.0
    # Second silence: stop prompting.
    assert m.timeout(20.0) == Say(Line.TAKE_YOUR_TIME)
    assert m.state is State.HOLD


def test_speech_after_a_silence_hold_is_an_answer():
    m = listening()
    m.timeout(8.0)
    speak(m, 9.0, 12.0)
    m.timeout(20.0)
    assert m.caller_turn("It goes up.", 35.0) == Respond(Cue.ANSWER)


def test_noise_with_no_words_restarts_the_wait():
    m = listening()
    m.caller_started_speaking(3.0)
    assert m.caller_turn("", 4.0) == Ignore()
    assert m.state is State.LISTENING
    assert m.deadline == 12.0


# --- thinking --------------------------------------------------------------------------


def test_trailing_off_gets_twelve_quiet_seconds():
    m = listening()
    assert m.caller_turn("So it's, um", 3.0) == Ignore()
    assert m.state is State.THINKING
    assert m.deadline == 15.0
    m.caller_started_speaking(9.0)
    assert m.deadline is None
    assert m.caller_turn("it's that the old bond pays less than new ones.", 13.0) == Respond(
        Cue.ANSWER
    )


def test_thinking_that_runs_out_becomes_stuck():
    m = listening()
    m.caller_turn("Because the", 3.0)
    assert m.timeout(15.0) == Respond(Cue.SMALLER_PROBE)
    speak(m, 16.0, 18.0)
    assert m.state is State.STUCK


# --- stuck -----------------------------------------------------------------------------


def test_dont_know_gets_the_smaller_question_then_the_answer():
    m = listening()
    assert m.caller_turn("I don't know.", 2.0) == Respond(Cue.SMALLER_PROBE)
    speak(m, 3.0, 6.0)
    assert m.state is State.STUCK
    assert m.caller_turn("No idea, sorry.", 9.0) == Respond(Cue.TELL)
    speak(m, 10.0, 15.0)
    assert m.state is State.LISTENING


def test_answering_the_smaller_question_leaves_stuck():
    m = listening()
    m.caller_turn("I don't know.", 2.0)
    speak(m, 3.0, 6.0)
    assert m.caller_turn("Oh, because new bonds pay more.", 9.0) == Respond(Cue.ANSWER)
    speak(m, 10.0, 12.0)
    assert m.state is State.LISTENING


# --- hold ------------------------------------------------------------------------------


def on_hold(now: float = 2.0) -> TurnStateMachine:
    m = listening()
    assert m.caller_turn("Hang on, I'm merging.", now) == Say(Line.TAKE_YOUR_TIME)
    speak(m, now + 0.5, now + 1.5)
    return m


def test_hold_waits_and_ignores_noise():
    m = on_hold()
    assert m.state is State.HOLD
    assert m.deadline == 62.0
    # Speaking "Take your time" didn't move us out of hold or start an 8 second timer.
    m.caller_started_speaking(10.0)
    assert m.caller_turn("Left here.", 11.0) == Ignore(forget=True)
    assert m.caller_turn("One sec.", 12.0) == Ignore()
    assert m.state is State.HOLD
    assert m.deadline == 62.0


def test_hold_checks_in_once_then_ends_kindly():
    m = on_hold()
    assert m.timeout(61.0) is None
    assert m.timeout(62.0) == Say(Line.CHECK_IN)
    speak(m, 62.5, 63.5)
    assert m.state is State.HOLD
    assert m.deadline == 122.0
    assert m.timeout(122.0) == Say(Line.HOLD_GOODBYE, end_call=True)
    assert m.deadline is None


@pytest.mark.parametrize(
    "text", ["Okay.", "I'm back.", "So I think it's because the new ones pay more."]
)
def test_coming_back_from_hold(text):
    m = on_hold()
    assert m.caller_turn(text, 30.0) == Respond(Cue.WELCOME_BACK)
    speak(m, 31.0, 33.0)
    assert m.state is State.LISTENING
    assert m.deadline == 41.0


def test_a_new_hold_gets_a_fresh_check_in():
    m = on_hold()
    m.timeout(62.0)
    m.caller_turn("Okay.", 70.0)
    speak(m, 71.0, 73.0)
    assert m.caller_turn("Hold on.", 75.0) == Say(Line.TAKE_YOUR_TIME)
    assert m.timeout(135.0) == Say(Line.CHECK_IN)


# --- speaking --------------------------------------------------------------------------


def test_being_interrupted():
    m = listening()
    m.caller_turn("Tell me about bonds.", 1.0)
    m.agent_started_speaking(2.0)
    m.caller_started_speaking(3.0)
    m.agent_stopped_speaking(3.2)
    # They're still talking, so no silence timer yet.
    assert m.deadline is None
    assert m.caller_turn("No, I meant government bonds.", 5.0) == Respond(Cue.ANSWER)


def test_audio_gaps_between_sentences_keep_the_stuck_state():
    m = listening()
    m.caller_turn("I don't know.", 1.0)
    speak(m, 2.0, 3.0)
    speak(m, 3.1, 5.0)
    assert m.state is State.STUCK


def test_no_dead_air_if_the_agent_never_speaks():
    m = listening()
    m.caller_turn("Tell me about bonds.", 1.0)
    assert m.deadline == 11.0
    assert m.timeout(11.0) == Say(Line.LOST_THREAD)
    assert m.timeout(21.0) == Say(Line.GLITCH_GOODBYE, end_call=True)


def test_watchdog_resets_once_the_agent_speaks():
    m = listening()
    m.caller_turn("Tell me about bonds.", 1.0)
    m.timeout(11.0)
    speak(m, 11.5, 13.0)
    m.caller_turn("I said tell me about bonds.", 15.0)
    assert m.timeout(25.0) == Say(Line.LOST_THREAD)


# --- the rest --------------------------------------------------------------------------


def test_three_short_answers_reads_as_distracted():
    m = listening()
    t = 0.0
    for text in ["Yeah.", "I guess."]:
        assert m.caller_turn(text, t + 1) == Respond(Cue.ANSWER)
        speak(m, t + 2, t + 3)
        t += 3
    assert m.caller_turn("Sure.", t + 1) == Respond(Cue.DISTRACTED)
    speak(m, t + 2, t + 3)
    assert m.caller_turn("Yep.", t + 5) == Respond(Cue.ANSWER)


def test_goodbye_ends_the_call_after_a_reply():
    m = listening()
    assert m.caller_turn("Okay I gotta go, bye.", 3.0) == Respond(Cue.GOODBYE, end_call=True)
    m = on_hold()
    assert m.caller_turn("Actually I have to go.", 20.0) == Respond(Cue.GOODBYE, end_call=True)


def test_reply_expected_from_outside():
    m = on_hold()
    m.reply_expected(30.0)
    assert m.state is State.SPEAKING
    speak(m, 31.0, 32.0)
    assert m.state is State.LISTENING
