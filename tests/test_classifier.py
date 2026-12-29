from phaedrus.classifier import parse
from phaedrus.core.turn_state import TurnKind


def test_a_label_is_read_however_the_model_dresses_it():
    assert parse("confused") is TurnKind.CONFUSED
    assert parse(" Answer.\n") is TurnKind.ANSWER
    assert parse('"unfinished"') is TurnKind.UNFINISHED
    assert parse("goodbye - they are leaving") is TurnKind.GOODBYE


def test_anything_else_is_no_label():
    assert parse("") is None
    assert parse("I think this is an answer") is None
