"""Defects found by the pre-release audit of the NAPLAN work."""

from __future__ import annotations

import pathlib
import random
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from mentar.engine import au_english_items, au_items  # noqa: E402
from mentar.naplan.items import ExamItem, score  # noqa: E402
from mentar.naplan.special import order_item  # noqa: E402


def test_no_preposition_option_is_also_a_conjunction():
    for seed in range(300):
        item = au_english_items.gen_word_classes_conj_prep_y6(random.Random(seed))
        assert "before" not in str(item)


def test_decimal_place_value_has_one_answer():
    for seed in range(500):
        problem = str(au_items.gen_decimal_place_value(random.Random(seed)))
        assert not any(f"In {d}.{d}," in problem for d in range(1, 10))


def test_put_in_order_never_starts_sorted():
    for seed in range(1000):
        item = order_item(5, random.Random(seed), "u")
        assert "|".join(item.choices) != item.answer


def test_a_leading_point_and_a_real_minus_sign_are_read():
    def item(answer, checker, answer_type):
        return ExamItem(uid="u", kind="text", stem="s", answer=answer, answer_type=answer_type,
                        checker=checker, group="g", node="n")

    assert score(item("0.25", "decimal_exact", "decimal"), ".25")
    assert score(item("-63", "int_exact", "int"), "\u221263")

