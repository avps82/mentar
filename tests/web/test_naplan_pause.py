"""A grown-up pauses a practice test: the clock stops, the questions are hidden, nothing
typed is lost, and only the parent's PIN starts or ends the pause."""

from __future__ import annotations

import json
import pathlib
import sys
from datetime import UTC, datetime, timedelta

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "web"))

from test_curriculum_toggle import _client, _skip_if_no_flask  # noqa: E402

from mentar import parent_pin  # noqa: E402
from mentar.naplan.results import compute_result  # noqa: E402
from mentar.naplan.session import ExamError, ExamSession  # noqa: E402

PIN = "2468-test"
T0 = datetime(2026, 3, 1, 9, tzinfo=UTC)


def _minutes(n):
    return timedelta(minutes=n)


def _running():
    exam = ExamSession.new(5, "numeracy", 1, T0)
    exam.start(T0)
    exam.begin_section(T0)
    return exam


# ── the rules ────────────────────────────────────────────────────────────────

def test_paused_time_is_given_back_and_recorded():
    exam = _running()
    left = exam.seconds_left(T0 + _minutes(5))
    exam.pause(T0 + _minutes(5))
    assert exam.seconds_left(T0 + _minutes(90)) == left
    assert not exam.tick(T0 + _minutes(90))  # no time-out while stopped
    exam.unpause(T0 + _minutes(65))
    assert exam.seconds_left(T0 + _minutes(65)) == left
    assert compute_result(exam.state)["pauses"] == 1
    assert compute_result(exam.state)["paused_minutes"] == 60


def test_nothing_new_is_answered_while_paused():
    exam = _running()
    uid = exam.items()[0].uid
    exam.pause(T0 + _minutes(1))
    exam.answer(uid, "A", False, T0 + _minutes(1) + timedelta(seconds=2))  # already on its way
    with pytest.raises(ExamError):
        exam.answer(uid, "B", False, T0 + _minutes(2))
    assert exam.response(uid)["response"] == "A"


def test_a_freeze_during_a_pause_does_not_give_the_time_back_twice():
    exam = _running()
    deadline = datetime.fromisoformat(exam.section["deadline"])
    exam.pause(T0 + _minutes(1))
    exam.interrupt(T0 + _minutes(11))
    exam.unpause(T0 + _minutes(21))  # already ended by the freeze
    exam.resume(T0 + _minutes(31))
    assert datetime.fromisoformat(exam.section["deadline"]) == deadline + _minutes(30)


# ── through the app ──────────────────────────────────────────────────────────

@pytest.fixture
def test_app(monkeypatch, tmp_path):
    _skip_if_no_flask()
    monkeypatch.setattr(parent_pin, "pin_path", lambda: tmp_path / "parent_pin.yaml")
    app_mod, client, *_rest = _client()
    pack = "au_naplan_year5_numeracy"
    if pack not in app_mod.SUBJECTS:
        client.post(f"/settings/curricula/{pack}/enable")
    client.get("/")
    parent_pin.set_pin(PIN)
    app_mod._PIN_GATE_BYPASS = False
    r = client.post("/naplan/new", data={"year": "5", "domain": "numeracy", "parent_pin": PIN})
    url = r.headers["Location"]
    client.post(f"{url}/act", data={"go": "start"})
    client.post(f"{url}/act", data={"go": "begin"})

    def state():
        return json.loads(app_mod._shared_store().list_exams()[0]["state_json"])

    return client, url, state


def _uid(client, url):
    page = client.get(url).get_data(as_text=True)
    return page.split('name="uid" value="')[1].split('"')[0]


def test_pause_needs_the_pin_but_keeps_the_answer_either_way(test_app):
    client, url, state = test_app
    uid = _uid(client, url)
    r = client.post(f"{url}/act", data={"go": "pause", "uid": uid, "response": "A",
                                        "parent_pin": "0000"})
    assert "pin=" in r.headers["Location"]
    assert not state().get("paused") and state()["responses"][uid]["response"] == "A"
    assert "not right" in client.get(r.headers["Location"]).get_data(as_text=True)

    client.post(f"{url}/act", data={"go": "pause", "uid": uid, "response": "B", "parent_pin": PIN})
    assert state()["paused"] and state()["responses"][uid]["response"] == "B"


def test_a_paused_test_shows_no_questions_and_only_the_pin_restarts_it(test_app):
    client, url, state = test_app
    uid = _uid(client, url)
    client.post(f"{url}/act", data={"go": "pause", "parent_pin": PIN})
    page = client.get(url).get_data(as_text=True)
    assert "Test paused" in page and "exam-stem" not in page and uid not in page
    assert client.post(f"{url}/beat").get_json()["screen"] == "paused"
    for extra in ({}, {"go": "unpause"}, {"go": "unpause", "parent_pin": "0000"},
                  {"go": "advance"}, {"go": "finish_section"}):
        client.post(f"{url}/act", data=extra)
        assert state()["paused"], extra
    client.post(f"{url}/act", data={"go": "unpause", "parent_pin": PIN})
    assert not state()["paused"] and "exam-stem" in client.get(url).get_data(as_text=True)
    assert "Paused 1 time by a grown-up so far" in client.get("/parent/naplan").get_data(as_text=True)


def test_a_pause_in_the_last_seconds_does_not_stretch_the_grace():
    """A pause leaves the deadline where it is until it ends, so an answer arriving
    after the deadline's grace is late whether or not the test was paused meanwhile."""
    exam = _running()
    uid = exam.items()[0].uid
    deadline = datetime.fromisoformat(exam.section["deadline"])
    exam.pause(deadline + timedelta(seconds=2))  # inside the grace, so nothing ended it
    with pytest.raises(ExamError):
        exam.answer(uid, "A", False, deadline + timedelta(seconds=4))
    assert exam.response(uid)["response"] == ""


def test_carrying_on_returns_to_the_question_the_child_was_on(test_app):
    client, url, state = test_app
    r = client.post(f"{url}/act", data={"go": "pause", "q": "2", "parent_pin": PIN})
    page = client.get(r.headers["Location"]).get_data(as_text=True)
    assert 'name="q" value="2"' in page
    r = client.post(f"{url}/act", data={"go": "unpause", "q": "2", "parent_pin": PIN})
    assert "q=2" in r.headers["Location"]


def test_words_from_a_stale_window_into_a_paused_test_are_screened_not_kept(test_app, monkeypatch):
    from mentar.web import naplan_routes

    client, url, state = test_app
    uid = _uid(client, url)
    client.post(f"{url}/act", data={"go": "pause", "parent_pin": PIN})
    later = datetime.now(UTC) + timedelta(minutes=1)
    monkeypatch.setattr(naplan_routes, "_now", lambda: later)
    r = client.post(f"{url}/act", data={"uid": uid, "response": "He hits me.", "go": "next"})
    assert r.headers["Location"].endswith("/frozen"), "what was typed is still read"
    assert state()["responses"].get(uid, {}).get("response", "") == "", \
        "typed into a stopped test from an old window: not an answer"


def test_the_parent_page_counts_a_pause_that_is_still_going_on(test_app):
    client, url, _state = test_app
    client.post(f"{url}/act", data={"go": "pause", "parent_pin": PIN})
    page = client.get("/parent/naplan").get_data(as_text=True)
    assert "Paused 1 time by a grown-up so far. It is paused now." in page
    client.post(f"{url}/act", data={"go": "unpause", "parent_pin": PIN})
    page = client.get("/parent/naplan").get_data(as_text=True)
    assert "Paused 1 time by a grown-up so far." in page and "paused now" not in page


# ── stopping, and the switch ─────────────────────────────────────────────────

def test_stopping_needs_the_pin_and_marks_what_was_answered(test_app):
    client, url, state = test_app
    uid = _uid(client, url)
    client.post(f"{url}/act", data={"go": "stop", "uid": uid, "response": "A", "parent_pin": "0000"})
    assert state()["screen"] == "testlet"
    client.post(f"{url}/act", data={"go": "stop", "uid": uid, "response": "B", "parent_pin": PIN})
    assert state()["screen"] == "finished" and state()["stopped"]
    assert state()["responses"][uid]["response"] == "B"
    assert client.get(url).status_code == 200
    assert "stopped this test early" in client.get("/parent/naplan").get_data(as_text=True)


def test_a_paused_test_can_be_stopped(test_app):
    client, url, state = test_app
    client.post(f"{url}/act", data={"go": "pause", "parent_pin": PIN})
    client.post(f"{url}/act", data={"go": "stop"})
    assert state()["paused"]
    client.post(f"{url}/act", data={"go": "stop", "parent_pin": PIN})
    assert state()["screen"] == "finished" and not state()["paused"]


def test_with_the_switch_off_pause_and_stop_need_no_pin(test_app):
    client, url, state = test_app
    parent_pin.set_asks({**parent_pin.DEFAULT_ASKS, "pause": False})
    page = client.get(url).get_data(as_text=True)
    assert 'id="naplan-pause"' in page and 'name="parent_pin"' not in page
    client.post(f"{url}/act", data={"go": "pause"})
    assert state()["paused"]
    client.post(f"{url}/act", data={"go": "unpause"})
    client.post(f"{url}/act", data={"go": "stop"})
    assert state()["screen"] == "finished"


def test_a_stopped_writing_test_says_nothing_about_questions(test_app):
    client, _url, _state = test_app
    pack = "au_naplan_year5_conventions"  # writing comes with it
    app_mod = sys.modules["mentar.web.app"]
    app_mod._PIN_GATE_BYPASS = True  # turning the pack on is not what is tested
    if pack not in app_mod.SUBJECTS:
        client.post(f"/settings/curricula/{pack}/enable")
    app_mod._PIN_GATE_BYPASS = False
    r = client.post("/naplan/new", data={"year": "5", "domain": "writing", "parent_pin": PIN})
    url = r.headers["Location"]
    for go in ("start", "begin"):
        client.post(f"{url}/act", data={"go": go})
    client.post(f"{url}/act", data={"go": "stop", "parent_pin": PIN})
    page = client.get("/parent/naplan").get_data(as_text=True)
    assert "stopped this test early" in page and "not reached" not in page
