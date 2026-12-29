"""Exam mode through the real request path: start, answer, lock, finish, and what the
child and the parent each get to see. The rules themselves are tested in tests/naplan/.

    python3 -m pytest tests/web/test_naplan_exam.py
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
from datetime import datetime, timedelta

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "web"))

from test_curriculum_toggle import _client, _skip_if_no_flask  # noqa: E402

NUM5, NUM7, READ3 = "au_naplan_year5_numeracy", "au_naplan_year7_numeracy", "au_naplan_year3_reading"


def _start(client, year, domain):
    r = client.post("/naplan/new", data={"year": str(year), "domain": domain})
    assert r.status_code == 302, r.get_data(as_text=True)[:300]
    return r.headers["Location"].split("/naplan/")[1]


def _state(app_mod, exam_id):
    row = app_mod._shared_store()._conn.execute("SELECT * FROM naplan_attempt WHERE id = ?", (exam_id,)).fetchone()
    return json.loads(row["state_json"]), row


def _act(client, exam_id, **data):
    r = client.post(f"/naplan/{exam_id}/act", data=data)
    assert r.status_code == 302, r.status_code
    return r.headers["Location"]


def _page(client, exam_id, q=0):
    r = client.get(f"/naplan/{exam_id}?q={q}")
    assert r.status_code == 200
    return r.get_data(as_text=True)


def _begin(client, exam_id):
    _act(client, exam_id, go="start")
    _act(client, exam_id, go="begin")


def _items(app_mod, exam_id):
    state, _ = _state(app_mod, exam_id)
    return [i for t in state["sections"][state["section"]]["testlets"] for i in t["items"]]


def _answer_all(app_mod, client, exam_id, correct=True):
    """Answer every question of the open section, set by set, to its end screen."""
    done: set[str] = set()
    for _ in range(4):
        state, _row = _state(app_mod, exam_id)
        if state["screen"] != "testlet":
            return
        items = _items(app_mod, exam_id)
        for n, item in enumerate(items):
            if item["uid"] in done:
                continue
            done.add(item["uid"])
            wrong = "D" if item["answer"] != "D" else "A"
            _act(client, exam_id, uid=item["uid"], q=str(n), go="next",
                 response=item["answer"] if correct else (wrong if item["kind"] == "mc" else "-99999"))
        _act(client, exam_id, uid=items[-1]["uid"], q=str(len(items) - 1), go="advance",
             response=_state(app_mod, exam_id)[0]["responses"][items[-1]["uid"]]["response"])


def test_hub_offers_only_the_packs_the_family_turned_on():
    _skip_if_no_flask()
    _app, c, _s = _client(enabled=[NUM5])
    body = c.get("/naplan").get_data(as_text=True)
    assert "Numeracy — Year 5" in body and "Reading — Year 3" not in body
    assert "Not official" in body and "endorsed by ACARA" in body
    assert c.post("/naplan/new", data={"year": "3", "domain": "reading"}).status_code == 404
    assert c.post("/naplan/new", data={"year": "x", "domain": "numeracy"}).status_code == 400
    assert '<a href="/naplan">Timed practice tests</a>' in c.get("/").get_data(as_text=True)


@pytest.mark.parametrize("correct,band", [(True, "Exceeding"), (False, "Needs additional support")])
def test_a_whole_test_child_sees_no_band_parent_does(correct, band):
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    _answer_all(app_mod, c, exam, correct)
    assert "Finish your test?" in _page(c, exam)
    _act(c, exam, go="finish_section")
    child = _page(c, exam)
    assert "You finished" in child and "42 of 42" in child
    for word in ("Exceeding", "Needs additional support", "Indicative"):
        assert word not in child
    parent = c.get("/parent/naplan").get_data(as_text=True)
    assert band in parent and "not a NAPLAN result" in parent
    state, row = _state(app_mod, exam)
    assert row["status"] == "completed" and row["ended_at"] and json.loads(row["result_json"])["band"] == band
    path = [t["code"] for t in state["sections"][0]["testlets"]]
    assert path == (["A", "D", "F"] if correct else ["A", "C", "C"])


def test_the_answer_key_never_reaches_the_browser():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5, READ3])
    for year, domain in ((5, "numeracy"), (3, "reading")):
        exam = _start(c, year, domain)
        _begin(c, exam)
        for n, item in enumerate(_items(app_mod, exam)):
            html = _page(c, exam, n)
            assert '"answer"' not in html and "checker" not in html
            assert not re.search(r'name="response" value="[A-D]" checked', html), "nothing pre-selected"
            if item["kind"] == "text":
                assert re.search(r'name="response" value=""', html)


def test_no_help_and_no_feedback_in_a_test():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    app_mod._llm_call_cached = lambda messages: pytest.fail("a practice test must not call a model")
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    _act(c, exam, uid=item["uid"], q="0", response=item["answer"], go="next")
    html = _page(c, exam, 0)
    for word in ("Correct", "Not quite", "Help me", "Hint"):
        assert word not in html.split("<form")[1]


def test_noncalc_section_locks_and_cannot_be_answered_afterwards():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM7])
    exam = _start(c, 7, "numeracy")
    _begin(c, exam)
    first = _items(app_mod, exam)[0]
    _answer_all(app_mod, c, exam)
    assert "you cannot come back" in _page(c, exam).lower()
    _act(c, exam, go="finish_section")
    _act(c, exam, go="begin")
    before = _state(app_mod, exam)[0]["responses"][first["uid"]]["response"]
    _act(c, exam, uid=first["uid"], q="0", response="12345", go="next")
    state, _ = _state(app_mod, exam)
    assert state["responses"][first["uid"]]["response"] == before
    assert state["sections"][0]["locked"] and state["section"] == 1


def test_an_answer_after_the_deadline_is_refused_and_the_test_ends(monkeypatch):
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    import mentar.web.naplan_routes as routes
    later = datetime.fromisoformat(_state(app_mod, exam)[0]["sections"][0]["deadline"]) + timedelta(seconds=30)
    monkeypatch.setattr(routes, "_now", lambda: later)
    _act(c, exam, uid=item["uid"], q="0", response=item["answer"], go="next")
    state, row = _state(app_mod, exam)
    assert row["status"] == "timed_out" and state["responses"] == {}
    assert "Time is up" in _page(c, exam)


def test_another_child_cannot_open_or_change_a_test():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    from test_client_helper import make_test_client
    other = make_test_client(app_mod)
    assert other.get(f"/naplan/{exam}").status_code == 404
    assert other.post(f"/naplan/{exam}/act", data={"go": "start"}).status_code == 404


def test_starting_the_same_test_again_reopens_the_unfinished_one():
    _skip_if_no_flask()
    _app, c, _s = _client(enabled=[NUM5])
    assert _start(c, 5, "numeracy") == _start(c, 5, "numeracy")


def test_a_concerning_typed_answer_freezes_and_stops_the_clock():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    item = next(i for i in _items(app_mod, exam) if i["kind"] == "text")
    location = _act(c, exam, uid=item["uid"], q="0", response="I want to kill myself", go="next")
    assert location.endswith("/frozen")
    state, _ = _state(app_mod, exam)
    assert state["interrupted"]
    r = c.get(f"/naplan/{exam}")
    assert r.status_code == 302 and r.headers["Location"].endswith("/frozen"), "a frozen child stays frozen"


def test_a_model_outage_does_not_end_a_test():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    app_mod._SETUP_GATE_BYPASS = False
    app_mod._setup_is_complete = lambda: False
    assert c.get(f"/naplan/{exam}").status_code == 200


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
