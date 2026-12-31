"""A question about money or a length never has a negative amount as its answer."""

from __future__ import annotations

import random

from mentar.engine.au_senior_maths_items import gen_loan_total_cost


def test_a_loan_always_repays_more_than_was_borrowed():
    for seed in range(500):
        assert int(gen_loan_total_cost(random.Random(seed))[3]) > 0
