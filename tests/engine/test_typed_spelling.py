"""Typed spelling in ordinary practice: find the misspelt word, type it correctly."""

from __future__ import annotations

import pathlib
import random
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from mentar.dialogue.controller import (  # noqa: E402
    _is_dont_know_or_question,
    _is_help_request,
    _is_stop,
)
from mentar.dialogue.text_cleanup import _scrub_answer_reveal  # noqa: E402
from mentar.engine import naplan_items as ni  # noqa: E402
from mentar.eval.verify_numeric import CheckResult, check  # noqa: E402
from mentar.safety.escalation import classify  # noqa: E402
from mentar.safety.language_gate import romanised_function_word_hits, script_signal  # noqa: E402

YEARS = (3, 5, 7, 9)


def _result(typed: str, truth: str = "beautiful") -> CheckResult:
    return check("word", "word_exact", typed, truth).result


@pytest.mark.parametrize("typed", ["beautiful", " Beautiful. ", '"BEAUTIFUL"', "beautiful!", "'beautiful'",
                                   "‘beautiful.’"])
def test_the_right_word_passes(typed):
    assert _result(typed) is CheckResult.PASS


@pytest.mark.parametrize("typed", ["beutiful", "beautifull", "beautifu", "butiful"])
def test_a_near_miss_is_wrong(typed):
    assert _result(typed) is CheckResult.FAIL


@pytest.mark.parametrize("typed", ["", "   ", "the beautiful one", "beautiful beutiful", "5",
                                   "beau1iful", "?", "beautiful-", "beautiful'", "beautiful’", "'beautiful",
                                   "'", "''", "<b>beautiful</b>"])
def test_anything_but_one_word_is_asked_again_not_marked(typed):
    assert _result(typed) is CheckResult.EXTRACT_FAIL


def test_apostrophes_and_hyphens_count():
    assert _result("o’clock", "o'clock") is CheckResult.PASS
    assert _result("oclock", "o'clock") is CheckResult.FAIL
    assert _result("well-known", "well-known") is CheckResult.PASS
    assert _result("x", "two words") is CheckResult.SAFE_REJECT


@pytest.mark.parametrize("year", YEARS)
def test_every_word_and_misspelling_reaches_the_marker(year):
    """A child's honest answer must not be read as stop, help, confusion or a safety alert."""
    for word in ni._PROOF[year]:
        for typed in (word, *ni._SPELL[year][word]):
            assert not _is_stop(typed), typed
            assert not _is_help_request(typed), typed
            assert not _is_dont_know_or_question(typed, "word"), typed
            assert classify(typed) is None, typed
            assert not script_signal(typed).dominant, typed
            assert not romanised_function_word_hits(typed), typed
        assert _result(word, word) is CheckResult.PASS, word


@pytest.mark.parametrize("year", YEARS)
def test_the_question_shows_a_misspelling_and_never_the_word(year):
    gen, rng = ni.gen_proofread_typed(year), random.Random(year)
    for _ in range(200):
        answer_type, checker, problem, word = gen(rng)
        assert (answer_type, checker) == ("word", "word_exact")
        assert ni.misspelling(year, word) in problem
        assert word.casefold() not in {t.strip('.,!?"“”').casefold() for t in problem.split()}


def test_help_text_that_names_the_word_is_cut():
    text = ("Say the word slowly and listen for each part of it, one at a time.\n"
            "It is spelt Because, with au in the middle.")
    assert "Because" not in _scrub_answer_reveal(text, "word", "because")
    assert _scrub_answer_reveal("Listen for each sound.", "word", "because") == "Listen for each sound."


@pytest.mark.parametrize("text,question", [
    ("what does that mean", True), ("is it a fraction", True), ("what's a noun", True),
    ("how", True), ("idk", True), ("island", False), ("canoe", False), ("whole", False),
])
def test_a_word_that_only_starts_like_a_question_is_an_answer(text, question):
    assert _is_dont_know_or_question(text) is question



@pytest.mark.parametrize("text", [
    "whats a noun", "hows that work", "whos right", "cant do it", "isnt it 5", "doesnt it end in e",
    "what’s a noun", "can’t do it",
])
def test_a_question_typed_without_its_apostrophe_is_still_a_question(text):
    """A child types "whats 3/4 mean" far more often than "what's": that must not be scored."""
    assert _is_dont_know_or_question(text) is True


def test_help_text_that_spells_the_word_out_is_cut():
    text = ("Say the word slowly and listen for each part of it, one at a time.\n"
            "You write it T-H-R-O-U-G-H, with ough at the end.")
    assert "T-H-R" not in _scrub_answer_reveal(text, "word", "through")
    spaced = "Clap each part of the word as you say it, slowly, then write it.\nb e c a u s e"
    assert "b e c" not in _scrub_answer_reveal(spaced, "word", "because")
    assert _scrub_answer_reveal("Go thorough the sounds.", "word", "through") == "Go thorough the sounds."


def test_a_spelling_sibling_holding_the_live_word_is_not_the_worked_example():
    """The fallback hint shows the worked sibling as it is: a sibling sentence with the
    live word spelt right in it would hand over the answer on the first Help press."""
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "dialogue"))
    from test_explain_mode_cards import PROMPTS, _FakeStore

    from mentar.dialogue.controller import SessionController
    from mentar.engine.itemgen import ItemGenerator

    def gen(rng):
        if rng.random() < 0.5:
            return ("word", "word_exact", "Type it correctly.\n\n“We caught the trian.”", "train")
        return ("word", "word_exact", "Type it correctly.\n\n“The train went throgh.”", "through")

    node = {"label": "spelling", "answer_type": "word", "checker": "word_exact",
            "expected_answer": "", "grounding": {}, "prerequisites": []}
    ctrl = SessionController(
        llm_call=lambda m: "", prompt_dir=PROMPTS, grounding_cfg={},
        curriculum={"sp": node}, db_store=_FakeStore(), learner_id="L",
        item_bank=ItemGenerator(generators={"sp": gen}), rng_seed=3,
    )
    ctrl.step(None)
    while ctrl._ctx.current_item.answer != "train":
        ctrl._ctx.current_item = ctrl._item_bank.example("sp")
    example = ctrl._worked_example_for("sp")
    assert "train" not in example.replace("trian", ""), example
