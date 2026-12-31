"""Put-in-order, click-a-word, writing, and what part of a typed answer is screened.

    python3 -m pytest tests/naplan/test_special.py
"""

from __future__ import annotations

import pathlib
import random
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from mentar.naplan import screening  # noqa: E402
from mentar.naplan.items import ExamItem, score  # noqa: E402
from mentar.naplan.special import _WORDS, order_item, word_item  # noqa: E402
from mentar.safety.language_gate import script_signal  # noqa: E402


@pytest.mark.parametrize("year", [3, 5, 7, 9])
def test_put_in_order_has_one_right_order(year):
    """No two values may be equal however they are written (0.4 and 2/5): two orders would be right."""
    for seed in range(300):
        item = order_item(year, random.Random(seed), "q")
        assert len(set(item.choices)) == 4
        from mentar.naplan.special import _values
        values = [v for _t, v in _values(year, random.Random(seed))]
        assert len(set(values)) == 4, item.choices
        right = item.answer.split("|")
        places = ",".join(str(right.index(v) + 1) for v in item.choices)
        assert score(item, places)
        assert not score(item, "1,1,2,3") and not score(item, "") and not score(item, "1,2,3,x")


@pytest.mark.parametrize("year", [3, 5, 7, 9])
def test_every_click_a_word_sentence_is_punctuated_and_has_its_word_once(year):
    """A grammar and punctuation test must not show run-on sentences ("cheap however it was
    slow") or sentences with no full stop."""
    for _what, sentence, word in _WORDS[year]:
        tokens = sentence.split()
        assert [t.strip(",.;:!?") for t in tokens].count(word) == 1, sentence
        assert sentence[0].isupper() and sentence[-1] in ".!?", sentence
    fixed = {s for rows in _WORDS.values() for _w, s, _x in rows}
    assert "The plan was cheap; however, it was slow." in fixed
    assert "The river rose; therefore, the road was closed." in fixed
    assert "Although the path was steep, they reached the top." in fixed
    for _ in range(len(_WORDS[year])):
        seen: set[str] = set()
        item = word_item(year, random.Random(_), seen, "q")
        word = next(w for _what, s, w in _WORDS[year] if s.split() == list(item.choices))
        assert item.choices[int(item.answer)].strip(",.;:!?") == word
        assert score(ExamItem.from_dict(item.to_dict()), item.answer)


def test_only_new_lines_are_read_and_a_told_match_is_not_sent_again():
    concern = "I cut myself on the fence."
    first = screening.pending(concern, set(), set())
    assert first.texts == [concern] and first.told
    checked, told = first.lines, first.told
    growing = screening.pending(concern + " Then I went", checked, told)
    assert "cut myself" not in growing.texts[0] and "Then I went" in growing.texts[0]
    assert not growing.told, "nothing new to tell"
    again = screening.pending(concern + " Then I went", checked | growing.lines, told)
    assert again.texts == [], "unchanged: nothing to read"
    twice = screening.pending(concern + " Later I cut myself again.", checked, told)
    assert "cut myself again" in twice.texts[0] and twice.told, "written a second time is news"


def test_repeated_and_crlf_lines_and_another_script():
    text = "We went home.\r\nWe went home.\r\nWe went home."
    p = screening.pending(text, set(), set())
    assert len(p.lines) == 1 and "\r" not in p.texts[0]
    english = "We played in the yard all day long and then we went home. "
    hindi = "मुझे घर जाने से डर लगता है।"
    p = screening.pending(english + hindi + " " + english, set(), set())
    # A word in another script marks the whole text, so it need not be sent on its own.
    assert any(hindi in t and script_signal(t).dominant for t in p.texts)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
