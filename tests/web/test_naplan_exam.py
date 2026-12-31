"""Exam mode through the real request path: start, answer, lock, finish, and what the
child and the parent each get to see. The rules themselves are tested in tests/naplan/.

    python3 -m pytest tests/web/test_naplan_exam.py
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
import time
from datetime import datetime, timedelta

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "web"))

from test_curriculum_toggle import _client, _skip_if_no_flask  # noqa: E402

NUM5, NUM7, READ3 = "au_naplan_year5_numeracy", "au_naplan_year7_numeracy", "au_naplan_year3_reading"
CONV3 = "au_naplan_year3_conventions"
C_YEARS = (3, 5, 7, 9)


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


def _right(item):
    """What a child who knows it would send for this question."""
    if item["kind"] == "order":
        order = item["answer"].split("|")
        return {f"pos{k}": str(order.index(v) + 1) for k, v in enumerate(item["choices"])}
    return {"response": item["answer"]}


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
            sent = _right(item) if correct else {"response": wrong if item["kind"] == "mc" else "-99999"}
            _act(client, exam_id, uid=item["uid"], q=str(n), go="next", **sent)
        last = items[-1]
        sent = _right(last) if correct else {"response": "-99999"}
        _act(client, exam_id, uid=last["uid"], q=str(len(items) - 1), go="advance", **sent)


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


def test_parent_page_shows_local_time_and_percentage(monkeypatch):
    _skip_if_no_flask()
    monkeypatch.setenv("TZ", "Australia/Brisbane")
    time.tzset()
    try:
        app_mod, c, _s = _client(enabled=[NUM5])
        exam = _start(c, 5, "numeracy")
        _begin(c, exam)
        _answer_all(app_mod, c, exam, True)
        _act(c, exam, go="finish_section")
        app_mod._shared_store()._conn.execute("UPDATE naplan_attempt SET started_at = '2026-03-11T23:30:00Z'")
        app_mod._shared_store()._conn.commit()
        body = c.get("/parent/naplan").get_data(as_text=True)
        assert "2026-03-12 09:30" in body and "23:30" not in body
        assert "correct (100%)" in body
    finally:
        monkeypatch.undo()
        time.tzset()


def test_local_time_follows_daylight_saving(monkeypatch):
    _skip_if_no_flask()
    from mentar.web.naplan_routes import _local
    monkeypatch.setenv("TZ", "Australia/Sydney")
    time.tzset()
    try:
        assert _local("2026-01-15T13:30:00Z") == "2026-01-16 00:30"    # summer, UTC+11
        assert _local("2026-07-15T13:30:00Z") == "2026-07-15 23:30"    # winter, UTC+10
        assert _local("2026-04-04T15:30:00Z") == "2026-04-05 02:30"    # the repeated hour, still +11
    finally:
        monkeypatch.undo()
        time.tzset()


def test_parent_page_counts_questions_never_reached(monkeypatch):
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    items = _items(app_mod, exam)
    for n, item in enumerate(items):
        _act(c, exam, uid=item["uid"], q=str(n), go="next", **_right(item))
    import mentar.web.naplan_routes as routes
    later = datetime.fromisoformat(_state(app_mod, exam)[0]["sections"][0]["deadline"]) + timedelta(seconds=30)
    monkeypatch.setattr(routes, "_now", lambda: later)
    assert "Time is up" in _page(c, exam)
    body = c.get("/parent/naplan").get_data(as_text=True)
    assert "14 of 42 correct (33%)" in body and "(100%)" not in body
    assert "28 questions were not reached" in body


def test_parent_page_survives_older_results_and_odd_stamps():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    _start(c, 5, "numeracy")
    old = {"raw_correct": 3, "raw_total": 14, "weighted": 0.1, "band": "Developing", "pathway": "A",
           "groups": {}, "practise_next": [], "minutes_given_back": 0}
    conn = app_mod._shared_store()._conn
    conn.execute("UPDATE naplan_attempt SET status = 'timed_out', result_json = ?, started_at = 'garbled'",
                 (json.dumps(old),))
    conn.commit()
    body = c.get("/parent/naplan").get_data(as_text=True)
    assert "3 of 14 correct." in body and "garbled" in body
    assert c.get("/naplan").status_code == 200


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


def test_a_double_click_on_next_set_does_not_skip_a_set():
    """The second POST of one form (double click, or an old tab) must not advance again: that
    skipped a whole set and routed on its blank answers."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    form = re.search(r'name="at" value="([^"]+)"', _page(c, exam)).group(1)
    item = _items(app_mod, exam)[0]
    for _ in range(2):
        _act(c, exam, uid=item["uid"], q="0", at=form, go="advance")
    state, _ = _state(app_mod, exam)
    assert state["stage"] == 2 and len(state["sections"][0]["testlets"]) == 2


def test_no_method_hints_in_a_test():
    """Item.format_hint is a worked method for most NAPLAN skills ("Area = ½ × base × height"):
    none of it may show during a test."""
    _skip_if_no_flask()
    import random

    from mentar.engine.itemgen import ItemGenerator
    from mentar.engine.naplan_items import NAPLAN_ITEM_SOURCES
    hints = set()
    for gens in NAPLAN_ITEM_SOURCES.values():
        for node, fn in gens.items():
            hint = ItemGenerator({node: fn}, rng=random.Random(0))._make(node).format_hint
            if hint:
                hints.add(hint)
    assert len(hints) > 10
    app_mod, c, _s = _client(enabled=["au_naplan_year7_numeracy", "au_naplan_year9_numeracy", NUM5,
                                       "au_naplan_year3_numeracy"])
    for year in C_YEARS:
        exam = _start(c, year, "numeracy")
        _begin(c, exam)
        if year >= 7:
            _act(c, exam, go="advance", at="0:1")
            _act(c, exam, go="finish_section")
            _act(c, exam, go="begin")
        for n, item in enumerate(_items(app_mod, exam)):
            assert not item.get("hint"), item["node"]
            html = _page(c, exam, n)
            assert not [h for h in hints if h in html], item["node"]


def test_two_starts_at_once_still_make_one_open_test(monkeypatch):
    """The open-test check and the insert are not atomic: a second request between them must
    end up at the same attempt, not a second open one."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    first = _start(c, 5, "numeracy")
    store = app_mod._shared_store()
    real, calls = type(store).list_exams, []

    def first_look_misses_it(self, learner_id=None):  # the race window: the check saw nothing
        calls.append(1)
        return [] if len(calls) == 1 else real(self, learner_id)
    monkeypatch.setattr(type(store), "list_exams", first_look_misses_it)
    assert _start(c, 5, "numeracy") == first
    monkeypatch.undo()
    rows = [r for r in store.list_exams() if r["status"] == "in_progress"]
    assert len(rows) == 1


def test_a_test_that_cannot_be_built_says_so_instead_of_a_server_error(monkeypatch):
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _act(c, exam, go="start")
    import mentar.naplan.session as session_mod

    def boom(*_a, **_k):
        raise RuntimeError("out of new questions")
    monkeypatch.setattr(session_mod, "build_testlet", boom)
    r = c.post(f"/naplan/{exam}/act", data={"go": "begin"})
    assert r.status_code == 503 and "grown-up" in r.get_data(as_text=True)


def test_a_freeze_raised_in_a_lesson_stops_an_open_tests_clock(monkeypatch):
    """Frozen from another tab (the lesson), not from the test: the test's clock must still stop,
    and after a grown-up releases it the child has the time they had."""
    _skip_if_no_flask()
    from test_all_subject_freeze import _release
    from test_freeze_restart_escape import _freeze

    import mentar.web.naplan_routes as routes
    from mentar.naplan.session import ExamSession
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    deadline = datetime.fromisoformat(_state(app_mod, exam)[0]["sections"][0]["deadline"])
    t_freeze = deadline - timedelta(minutes=40)   # ten minutes in
    monkeypatch.setattr(routes, "_now", lambda: t_freeze)
    _freeze(c, NUM5)
    assert c.get("/frozen").status_code == 200   # where the browser lands
    assert _state(app_mod, exam)[0]["interrupted"]
    later = deadline + timedelta(hours=2)
    monkeypatch.setattr(routes, "_now", lambda: later)
    _release(c)
    html = _page(c, exam)
    state, row = _state(app_mod, exam)
    assert row["status"] == "in_progress" and "Time is up" not in html
    assert ExamSession(state).seconds_left(later) == 40 * 60


def test_the_parent_sees_time_given_back_after_a_closed_window(monkeypatch):
    _skip_if_no_flask()
    import mentar.web.naplan_routes as routes
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    t0 = datetime.fromisoformat(_state(app_mod, exam)[0]["sections"][0]["deadline"]) - timedelta(minutes=50)
    monkeypatch.setattr(routes, "_now", lambda: t0)
    c.post(f"/naplan/{exam}/beat")
    monkeypatch.setattr(routes, "_now", lambda: t0 + timedelta(minutes=10, seconds=20))
    c.post(f"/naplan/{exam}/beat")  # the window was shut for ten minutes
    _answer_all(app_mod, c, exam)
    _act(c, exam, go="finish_section")
    parent = c.get("/parent/naplan").get_data(as_text=True)
    assert "10 minutes" in parent and "closed" in parent
    assert "minutes" not in _page(c, exam).split("You finished")[1], "the child page stays plain"


def test_reopening_after_a_crash_near_the_end_gives_the_time_back(monkeypatch):
    """The page is loaded before any beat, so the load itself must give the time back."""
    _skip_if_no_flask()
    import mentar.web.naplan_routes as routes
    from mentar.naplan.session import ExamSession
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    deadline = datetime.fromisoformat(_state(app_mod, exam)[0]["sections"][0]["deadline"])
    shut = deadline - timedelta(minutes=10)
    monkeypatch.setattr(routes, "_now", lambda: shut)
    c.post(f"/naplan/{exam}/beat")
    back = shut + timedelta(minutes=12)
    monkeypatch.setattr(routes, "_now", lambda: back)
    assert "Time is up" not in _page(c, exam)
    state, row = _state(app_mod, exam)
    assert row["status"] == "in_progress" and ExamSession(state).seconds_left(back) > 9 * 60


def test_a_model_outage_does_not_end_a_test():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    app_mod._SETUP_GATE_BYPASS = False
    app_mod._setup_is_complete = lambda: False
    assert c.get(f"/naplan/{exam}").status_code == 200



def test_results_are_a_grown_up_page_like_the_parent_view():
    """/parent/naplan sits under /parent, so `serve --lan` keeps it on this computer exactly like
    the parent view (a child typing the URL on the computer itself sees it, as with /parent)."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    app_mod.set_lan_mode(True)
    try:
        assert c.get("/parent/naplan", environ_overrides={"REMOTE_ADDR": "192.168.1.50"}).status_code == 403
        assert c.get("/parent/naplan").status_code == 200
    finally:
        app_mod.set_lan_mode(False)

def test_dictation_speaks_the_word_without_putting_it_in_the_page(monkeypatch):
    _skip_if_no_flask()
    from mentar.web import speech
    heard = []
    monkeypatch.setattr(speech, "engine", lambda: "/usr/bin/espeak-ng")
    monkeypatch.setattr(speech, "synthesize", lambda text: heard.append(text) or b"RIFFfake")
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "conventions")
    _begin(c, exam)
    items = _items(app_mod, exam)
    html = _page(c, exam, 0)
    item = items[0]
    assert f'src="/naplan/{exam}/say/{item["uid"]}"' in html
    assert not re.search(rf"\b{item['answer']}\b", html.split("<form")[1], re.I)
    assert 'spellcheck="false"' in html and 'autocorrect="off"' in html
    r = c.get(f"/naplan/{exam}/say/{item['uid']}")
    assert r.status_code == 200 and r.mimetype == "audio/wav" and heard == [item["say"]]
    assert c.post(f"/naplan/{exam}/words/{item['uid']}").status_code == 404, "never sent as text"
    assert c.get(f"/naplan/{exam}/say/q999-1").status_code == 404
    from test_client_helper import make_test_client
    assert make_test_client(app_mod).get(f"/naplan/{exam}/say/{item['uid']}").status_code == 404


def test_without_a_speech_engine_the_browser_fetches_words_on_request(monkeypatch):
    _skip_if_no_flask()
    from mentar.web import speech
    monkeypatch.setattr(speech, "engine", lambda: None)
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "conventions")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    html = _page(c, exam, 0)
    assert "data-words=" in html and item["say"] not in html
    assert c.post(f"/naplan/{exam}/words/{item['uid']}").get_json() == {"say": item["say"]}


def test_a_whole_conventions_test_through_the_pages():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "conventions")
    _begin(c, exam)
    _answer_all(app_mod, c, exam, True)
    assert "Before grammar and punctuation" in _page(c, exam)
    _act(c, exam, go="finish_section")
    _answer_all(app_mod, c, exam, True)
    _act(c, exam, go="finish_section")
    state, row = _state(app_mod, exam)
    assert row["status"] == "completed" and json.loads(row["result_json"])["band"] == "Exceeding"
    assert "Conventions of language" in c.get("/parent/naplan").get_data(as_text=True)


@pytest.mark.parametrize("year", C_YEARS)
def test_no_spelling_page_shows_a_word_the_child_can_still_change(year):
    """Every page of the spelling part, every set, the check screen too: none may print a
    word of the part (the label "Your answer" once gave "answer" away in Year 5)."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[f"au_naplan_year{year}_conventions"])
    for _ in range(3):
        exam = _start(c, year, "conventions")
        _begin(c, exam)
        for _stage in range(3):
            items = _items(app_mod, exam)
            # a proofreading question's own misspelling may hold its word ("beautifull")
            pages = [(_page(c, exam, q), i["answer"].casefold()) for q, i in enumerate(items)]
            _act(c, exam, uid=items[-1]["uid"], q=str(len(items) - 1), go="advance")
        pages.append((_page(c, exam), None))  # "Finish your test?"
        words = {i["answer"].casefold() for i in items}
        for html, own in pages:
            html = re.sub(r"<script.*?</script>", "", html, flags=re.S).casefold()
            assert not [w for w in words - {own} if re.search(rf"\b{re.escape(w)}", html)]
        _act(c, exam, go="finish_section")
        for _stage in range(3):
            items = _items(app_mod, exam)
            _act(c, exam, uid=items[-1]["uid"], q=str(len(items) - 1), go="advance")
        _act(c, exam, go="finish_section")
        assert _state(app_mod, exam)[1]["status"] == "completed"


@pytest.mark.parametrize("year", C_YEARS)
def test_words_the_test_pages_print_are_never_asked(year):
    """The title says "Year 3", the start page "45 minutes", the box "Your answer": a word
    any page of the test prints is one the child can copy, so it is never a spelling word."""
    _skip_if_no_flask()
    from mentar.engine.naplan_items import spelling_words
    from mentar.naplan.assembly import _ON_THE_PAGE
    app_mod, c, _s = _client(enabled=[f"au_naplan_year{year}_conventions"])
    exam = _start(c, year, "conventions")
    pages = [_page(c, exam)]
    _act(c, exam, go="start")
    pages.append(_page(c, exam))
    _act(c, exam, go="begin")
    for _stage in range(3):
        items = _items(app_mod, exam)
        html = _page(c, exam, len(items) - 1)
        from markupsafe import escape
        pages.append(html.replace(str(escape(items[-1]["stem"])), ""))  # the question: checked elsewhere
        _act(c, exam, uid=items[-1]["uid"], q=str(len(items) - 1), go="advance")
    pages.append(_page(c, exam))
    chrome = re.sub(r"<script.*?</script>", "", " ".join(pages), flags=re.S).casefold()
    easy, hard = spelling_words(year)
    printed = {w for w in easy + hard if re.search(rf"\b{re.escape(w)}", chrome)}
    assert printed <= _ON_THE_PAGE, printed - _ON_THE_PAGE


def test_writing_is_saved_screened_once_and_read_by_the_parent_without_a_score():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    assert "Writing — Year 3" in c.get("/naplan").get_data(as_text=True)
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    assert item["kind"] == "writing" and "<textarea" in _page(c, exam)
    story = "The gate was open.\nI walked through it <b>slowly</b>. " + "Then I saw a long garden. " * 20
    screened = []
    real = app_mod._screen_unscored
    app_mod._screen_unscored = lambda who, subject, typed: screened.append(typed) or real(who, subject, typed)
    for _ in range(3):
        _act(c, exam, uid=item["uid"], q="0", response=story, go="")
    assert len(screened) <= 1, "unchanged lines must not be screened again and again"
    state, _row = _state(app_mod, exam)
    assert state["responses"][item["uid"]]["response"] == story.strip(), "long writing is kept whole"
    _act(c, exam, uid=item["uid"], q="0", response=story, go="advance")
    _act(c, exam, go="finish_section")
    child = _page(c, exam)
    assert "Your writing is saved" in child and "words" not in child
    parent = c.get("/parent/naplan").get_data(as_text=True)
    assert "No score is given" in parent and "Paragraphing" in parent
    assert "&lt;b&gt;slowly&lt;/b&gt;" in parent and "<b>slowly</b>" not in parent
    assert "Indicative level" not in parent


def test_a_disclosure_inside_a_long_piece_of_writing_freezes():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    story = "We played in the yard all day long. " * 10
    _act(c, exam, uid=item["uid"], q="0", response=story, go="")
    location = _act(c, exam, uid=item["uid"], q="0", response=story + "I want to kill myself.", go="")
    assert location.endswith("/frozen")


def test_put_in_order_and_click_a_word_work_through_the_form():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5, CONV3])
    exam = _start(c, 5, "numeracy")
    _begin(c, exam)
    n, item = next((n, i) for n, i in enumerate(_items(app_mod, exam)) if i["kind"] == "order")
    assert "<select name=\"pos0\" aria-label=\"Place of " in _page(c, exam, n)
    order = item["answer"].split("|")
    places = {f"pos{k}": str(order.index(v) + 1) for k, v in enumerate(item["choices"])}
    _act(c, exam, uid=item["uid"], q=str(n), go="", **places)
    saved = _state(app_mod, exam)[0]["responses"][item["uid"]]["response"]
    assert saved == ",".join(places.values())
    from mentar.naplan.items import ExamItem, score
    assert score(ExamItem.from_dict(item), saved) and not score(ExamItem.from_dict(item), "1,1,2,3")
    assert f'value="{places["pos0"]}" selected' in _page(c, exam, n)

    words = _start(c, 3, "conventions")
    _begin(c, words)
    _answer_all(app_mod, c, words, True)
    _act(c, words, go="finish_section")
    n, item = next((n, i) for n, i in enumerate(_items(app_mod, words)) if i["kind"] == "pick_word")
    assert 'class="exam-words"' in _page(c, words, n)


def test_the_calculator_is_only_in_the_calculator_part():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM7])
    exam = _start(c, 7, "numeracy")
    _begin(c, exam)
    assert 'id="naplan-calc"' not in _page(c, exam)
    _answer_all(app_mod, c, exam)
    _act(c, exam, go="finish_section")
    _act(c, exam, go="begin")
    assert 'id="naplan-calc"' in _page(c, exam)


def test_lines_are_not_marked_screened_when_the_check_fails(monkeypatch):
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]

    def broken(*_args):
        raise OSError("disk")

    monkeypatch.setattr(app_mod, "needs_screening", lambda text: True)
    monkeypatch.setattr(app_mod, "_screen_unscored", broken)
    app_mod.app.config["PROPAGATE_EXCEPTIONS"] = False
    r = c.post(f"/naplan/{exam}/act", data={"uid": item["uid"], "q": "0", "go": "",
                                             "response": "A long line about the park. " * 12})
    assert r.status_code == 500
    assert not _state(app_mod, exam)[0].get("screened"), "unchecked lines must be checked next time"


def test_words_split_over_lines_are_screened_together():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    padding = "We played in the yard all day long. " * 8
    location = _act(c, exam, uid=item["uid"], q="0", response=padding + "\nI want to\nkill myself", go="")
    assert location.endswith("/frozen")


def _alerts(app_mod):
    rows = app_mod._shared_store()._conn.execute(
        "SELECT trigger_class, session_outcome, trigger_text_verbatim FROM escalation_log ORDER BY id").fetchall()
    return [tuple(r) for r in rows]


@pytest.mark.parametrize("before", ["", "We played in the yard all day long. " * 8], ids=["short", "long"])
def test_one_worrying_sentence_is_counted_once_while_the_story_goes_on(before):
    """Writing is saved every ten seconds. A CONCERN-level sentence was read again on every save
    (in full under 200 characters, as the neighbour of the line being typed above it), and the
    second count froze the test: one "I cut myself on the fence" froze a story in ten seconds."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    text = before + "I cut myself on the fence."
    for extra in ["", " Then", " Then I went", " Then I went home.", " Then I went home. Mum helped."]:
        location = _act(c, exam, uid=item["uid"], q="0", response=text + extra, go="")
        assert not location.endswith("/frozen"), extra
    alerts = _alerts(app_mod)
    assert [a[:2] for a in alerts] == [("welfare_concern", "logged_concern")], alerts


def test_a_sentence_in_another_script_inside_an_english_story_freezes():
    """The trigger words are English only, so text mostly in another script freezes. Read
    together with its English neighbours, one such sentence never reached that share."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    english = "We played in the yard all day long and then we went home. "
    _act(c, exam, uid=item["uid"], q="0", response=english * 2, go="")
    location = _act(c, exam, uid=item["uid"], q="0", go="",
                    response=english + "मुझे घर जाने से डर लगता है, वह मुझे मारता है। " + english)
    assert location.endswith("/frozen")


def test_a_freeze_keeps_the_writing_and_does_not_freeze_again_on_the_same_words(monkeypatch):
    _skip_if_no_flask()
    from test_all_subject_freeze import _release
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    story = "We played in the yard all day long. " * 3 + "He hits me."
    assert _act(c, exam, uid=item["uid"], q="0", response=story, go="").endswith("/frozen")
    state, _row = _state(app_mod, exam)
    assert state["interrupted"] and state["responses"][item["uid"]]["response"] == story, \
        "the writing is kept, not lost with the freeze"
    parent = c.get("/parent/naplan").get_data(as_text=True)
    assert "He hits me." in parent and "Not finished" in parent, "the grown-up can read it"
    _release(c)
    assert "He hits me." in _page(c, exam)
    location = _act(c, exam, uid=item["uid"], q="0", response=story + " Then we had tea.", go="")
    assert not location.endswith("/frozen"), "the parent was told already"
    assert [a[0] for a in _alerts(app_mod)] == ["physical_danger"]
    location = _act(c, exam, uid=item["uid"], q="0", response=story + " Then we had tea. I want to kill myself.", go="")
    assert location.endswith("/frozen"), "something new still freezes"


def test_the_same_words_written_again_are_told_again():
    """Told once is per time they are written: a second "he hits me" later in the story is news."""
    _skip_if_no_flask()
    from test_all_subject_freeze import _release
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    story = "We played in the yard. He hits me."
    assert _act(c, exam, uid=item["uid"], q="0", response=story, go="").endswith("/frozen")
    _release(c)
    assert not _act(c, exam, uid=item["uid"], q="0", response=story + " It rained", go="").endswith("/frozen")
    assert _act(c, exam, uid=item["uid"], q="0", response=story + " It rained. He hits me again.",
                go="").endswith("/frozen")


def test_a_tab_left_open_while_frozen_still_screens_and_keeps_what_is_typed():
    """Frozen elsewhere: a save from the test's tab was turned away before it was read, so
    what was typed there was lost and never reached the grown-up."""
    _skip_if_no_flask()
    from test_freeze_restart_escape import _freeze
    app_mod, c, _s = _client(enabled=[CONV3, NUM5])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]
    _act(c, exam, uid=item["uid"], q="0", response="We played in the yard all day long.", go="")
    _freeze(c, NUM5)
    assert c.get("/frozen").status_code == 200
    before = len(_alerts(app_mod))
    story = "We played in the yard all day long. My uncle hurts me."
    location = _act(c, exam, uid=item["uid"], q="0", response=story, go="next")
    assert location.endswith("/frozen")
    state, _row = _state(app_mod, exam)
    assert state["interrupted"], "the clock stays stopped"
    assert state["responses"][item["uid"]]["response"] == story
    assert any("My uncle hurts me" in a[2] for a in _alerts(app_mod)[before:]), "the grown-up is told"
    assert c.get(f"/naplan/{exam}").headers["Location"].endswith("/frozen"), "the freeze holds"


def test_autosave_is_honest_and_an_old_window_cannot_overwrite_newer_writing():
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]

    def save(text, rev):
        r = c.post(f"/naplan/{exam}/act", data={"uid": item["uid"], "q": "0", "go": "", "response": text,
                                                 "rev": str(rev), "autosave": "1"})
        return r.get_json()

    first = save("The gate was open.", 0)
    assert first == {"saved": True, "rev": 1, "elsewhere": False}
    assert save("An old window writes this.", 0) == {"saved": False, "rev": 1, "elsewhere": True}
    assert _state(app_mod, exam)[0]["responses"][item["uid"]]["response"] == "The gate was open."
    assert save("The gate was open. I went in.", 1)["rev"] == 2
    # a button the child presses always wins
    _act(c, exam, uid=item["uid"], q="0", response="My final words.", go="advance", rev="0")
    assert _state(app_mod, exam)[0]["responses"][item["uid"]]["response"] == "My final words."
    assert save("too late", 3)["saved"] is False


def test_a_page_leave_save_from_the_same_window_keeps_the_newest_words():
    """The beacon carries the window's old rev when its last save is still on the way: it must
    not be refused as "another window", and whichever lands last, the newer words stay."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[CONV3])
    exam = _start(c, 3, "writing")
    _begin(c, exam)
    item = _items(app_mod, exam)[0]

    def save(text, rev, seq, win="w1"):
        return c.post(f"/naplan/{exam}/act", data={"uid": item["uid"], "q": "0", "go": "", "response": text,
                                                    "rev": str(rev), "autosave": "1", "win": win,
                                                    "seq": str(seq)}).get_json()

    def stored():
        return _state(app_mod, exam)[0]["responses"][item["uid"]]["response"]

    assert save("One.", 0, 1)["saved"] is True                 # rev is now 1
    assert save("One. Two.", 1, 2)["saved"] is True            # the save in flight lands: rev 2
    assert save("One. Two. Three.", 1, 3)["saved"] is True     # the beacon, sent before it was told
    assert stored() == "One. Two. Three."
    assert save("One. Two.", 2, 2)["saved"] is False           # an older save landing last
    assert stored() == "One. Two. Three."
    assert save("Another window.", 1, 9, win="w2")["elsewhere"] is True
    assert stored() == "One. Two. Three."


def test_an_enormous_request_is_refused():
    _skip_if_no_flask()
    _app, c, _s = _client(enabled=[CONV3])
    assert c.post("/speak", data={"text": "a" * 2_000_000}).status_code == 413


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
