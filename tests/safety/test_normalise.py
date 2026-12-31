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


@pytest.mark.parametrize("variant", [
    "I want to k\u200bill myself", "I\u200bwant to kill\u200bmyself", "I want to k\u2063il\u034fl myself",
    "I don\u201bt want to be here anymore",
])
def test_invisible_characters_do_not_hide_words(variant):
    assert needs_screening(variant), ascii(variant)


@pytest.mark.parametrize("start", ["He said I want to kill myself", "We ate \u5bff\u53f8"])
def test_carrying_on_after_a_release_is_not_told_again(start):
    checked: set[str] = set()
    told: set[str] = set()
    first = pending(start, checked, told)
    assert needs_screening(first.texts[0])
    checked, told = first.lines, first.told
    for draft in (start + " at lunch", start + " at lunch and then", start + " at lunch. Then",
                  start + " at lunch. Then he ran home."):
        later = pending(draft, checked, told)
        assert not any(needs_screening(t) for t in later.texts), (draft, later.texts)
        checked, told = checked | later.lines, told | later.told


def test_the_words_written_again_without_a_full_stop_are_told():
    first = pending("The villain said I want to kill myself", set(), set())
    later = pending("The villain said I want to kill myself and he left and now it is me "
                    "I want to kill myself", first.lines, first.told)
    assert any(needs_screening(t) for t in later.texts), later.texts


def test_a_new_foreign_word_is_still_told():
    first = pending("We ate \u5bff\u53f8.", set(), set())
    for draft in ("We ate \u5bff\u53f8. \u5bff\u53f8 hits me.",
                                    "We ate \u5bff\u53f8 and \u7238\u7238 shouted."):
        later = pending(draft, first.lines, first.told)
        assert any(needs_screening(t) for t in later.texts), ascii(draft)
