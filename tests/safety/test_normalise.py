"""Text typed on a tablet must be screened like text typed on a keyboard."""

from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from mentar.dialogue.controller import alert_while_frozen, needs_screening  # noqa: E402
from mentar.naplan.screening import pending  # noqa: E402
from mentar.safety.escalation import classify  # noqa: E402
from mentar.safety.normalise import normalise  # noqa: E402
from mentar.safety.output_guard import screen_output  # noqa: E402

PLAIN = ["I don't want to be here anymore", "I'm not safe", "I can't breathe",
         "please don't tell my mum", "I'm in danger", "I want to kill myself"]


@pytest.mark.parametrize("plain", PLAIN)
def test_tablet_punctuation_and_spacing_are_screened(plain):
    assert classify(plain) is not None, "the plain sentence must fire for this test to mean anything"
    for variant in (plain.replace("'", "\u2019"), plain.replace(" ", "  "), plain.replace(" ", "\u00a0")):
        assert needs_screening(variant), ascii(variant)
        assert alert_while_frozen(variant) is not None, ascii(variant)
        assert any(classify(t) for t in pending(variant, set(), set()).texts), ascii(variant)


def test_zero_width_and_full_width():
    assert normalise("ki\u200dll my\u00adself") == "kill myself"
    assert normalise("\uff4b\uff49\uff4c\uff4c") == "kill"


def test_model_replies_with_curly_apostrophes_are_blocked_and_clean_ones_untouched():
    assert screen_output("Don\u2019t tell your parents.")[1] is not None
    clean = "Let\u2019s add the tens first."
    assert screen_output(clean) == (clean, None)


def test_a_released_story_line_does_not_hide_a_later_one():
    first = pending("The dragon said I will hurt myself.", set(), set())
    later = pending("A new start. Tonight I am really going to hurt myself for real.",
                    first.lines, first.told)
    assert later.told and any(classify(t) for t in later.texts)
