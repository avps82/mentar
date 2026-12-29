"""A question that names the bottom number is not answered by an equal fraction
with another one: typing "1/2" back at "equal to 1/2 with denominator 6"."""

from __future__ import annotations

import random

import pytest

from mentar.dialogue.controller import FSMState, SessionController
from mentar.engine.itembank import load_item_bank
from mentar.engine.itemgen import ItemGenerator
from tests.dialogue.test_controller import PROMPTS, REPO, _FakeStore

NODE = "equivalent_fractions"
CURRICULUM = {NODE: {"label": "equivalent fractions", "answer_type": "fraction",
                     "checker": "fraction_equiv", "expected_answer": "", "grounding": {},
                     "prerequisites": []}}


def _start():
    store = _FakeStore()
    ctrl = SessionController(
        llm_call=lambda msgs: "A hint.", prompt_dir=PROMPTS, grounding_cfg={},
        curriculum=CURRICULUM, db_store=store, learner_id="t",
        item_bank=ItemGenerator(rng=random.Random(3)),
    )
    ctrl.step(None)
    item = ctrl._ctx.current_item
    assert "with denominator" in item.problem and ctrl.state == FSMState.AWAIT_ANSWER.value
    return ctrl, store, item


def _copied(item) -> str:
    return item.problem.split("equal to ")[1].split()[0]


def test_typing_the_question_back_is_not_marked():
    ctrl, store, item = _start()
    turn = ctrl.step(_copied(item))
    assert turn.state == FSMState.AWAIT_ANSWER.value
    assert f"asks for {item.problem.split()[-1].rstrip('.')}" in turn.text
    assert store._mastery == {}, "nothing was scored"


def test_the_asked_form_still_passes():
    ctrl, store, item = _start()
    ctrl.step(item.answer)
    assert ctrl._ctx.last_scored_correct is True


def test_a_wrong_amount_is_still_wrong():
    ctrl, _, item = _start()
    ctrl.step(f"1/{item.answer.split('/')[1]}0")
    assert ctrl._ctx.last_scored_correct is False


def test_three_copies_in_a_row_bring_help():
    ctrl, _, item = _start()
    for _ in range(2):
        ctrl.step(_copied(item))
    turn = ctrl.step(_copied(item))
    assert turn.state != FSMState.AWAIT_ANSWER.value


@pytest.mark.parametrize("loop", ["probe", "recheck"])
def test_the_other_two_marking_places_ask_again_too(loop):
    ctrl, store, item = _start()
    ctx = ctrl._ctx
    if loop == "probe":
        ctx.state, ctx.probe_answer = FSMState.PROBE_SCORE, _copied(item)
        handler, waiting = ctrl._do_probe_score, FSMState.PROBE_AWAIT_ANSWER
    else:
        ctx.state, ctx.help_answer = FSMState.HELP_RECHECK_SCORE, _copied(item)
        handler, waiting = ctrl._do_help_recheck_score, FSMState.HELP_RECHECK_AWAIT
    text, _ = handler()
    assert ctx.state == waiting and "same amount" in text and store._mastery == {}


def test_every_bank_question_that_names_a_form_still_accepts_its_own_answer():
    bank = load_item_bank(REPO / "curriculum" / "itembank" / "pilot_fractions.jsonl")
    ctrl, _, _ = _start()
    for _ in range(30):
        item = bank.sample(NODE)
        ctrl._ctx.current_item = item
        ctrl._ctx.state, ctrl._ctx.current_answer = FSMState.SCORE, item.answer
        ctrl._do_score()
        assert ctrl._ctx.last_scored_correct is True, item.problem
