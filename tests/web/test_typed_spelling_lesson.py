"""Typed spelling through the real lesson: the answer box, the marking, a plea for help."""

from __future__ import annotations

import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_curriculum_toggle import _client, _skip_if_no_flask  # noqa: E402

PACK, NODE = "au_naplan_year3_conventions", "nap3c_spelltype"


def _lesson(monkeypatch):
    _skip_if_no_flask()
    app_mod, client, *_rest = _client()
    if PACK not in app_mod.SUBJECTS:
        client.post(f"/settings/curricula/{PACK}/enable")
    client.get("/")
    client.post("/choose", data={"subject": PACK, "topic": NODE})
    page = client.get("/learn").get_data(as_text=True)
    with client.session_transaction() as s:
        ctrl = app_mod._controllers[s["learner_uuid"]]
    return client, ctrl, page


def test_the_box_does_not_help_the_child_spell(monkeypatch):
    _client_, ctrl, page = _lesson(monkeypatch)
    assert ctrl._ctx.current_item.answer_type == "word"
    assert 'spellcheck="false"' in page and 'autocorrect="off"' in page
    # a cap would cut off the rest of what a child types, unread by the safety check
    assert "maxlength" not in page.split('placeholder="Type the word')[1].split(">")[0]
    # whole words only: the misspelling can contain the answer ("beautifull" / "beautiful")
    item = ctrl._ctx.current_item
    assert not re.search(rf"\b{re.escape(item.answer)}\b", item.problem)


@pytest.mark.parametrize("typed,scored", [("right", True), ("zzzz", False)])
def test_a_typed_word_is_marked(monkeypatch, typed, scored):
    client, ctrl, _page = _lesson(monkeypatch)
    word = ctrl._ctx.current_item.answer
    seen = []
    real = ctrl._log_response
    monkeypatch.setattr(ctrl, "_log_response",
                        lambda *a, **kw: seen.append(kw["scored"]) or real(*a, **kw))
    client.post("/answer", data={"answer": word if typed == "right" else typed})
    assert seen == [scored]


def test_two_words_are_asked_again(monkeypatch):
    client, ctrl, _page = _lesson(monkeypatch)
    before = ctrl._ctx.current_item
    r = client.post("/answer", data={"answer": "the word"}, follow_redirects=True)
    assert "just the one word" in r.get_data(as_text=True)
    assert ctrl._ctx.current_item is before
