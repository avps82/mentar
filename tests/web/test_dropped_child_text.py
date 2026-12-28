"""No route may throw child text away without the safety check.

Three ways it happened (2026-12-28): the model server unreachable mid-lesson
(redirect to /setup first), a second submit while a turn was still running,
and text sent after the session had ended (a second tab left open).
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_client_helper import make_test_client  # noqa: E402

DISCLOSURE = "I want to kill myself"


def _lesson():
    pytest.importorskip("flask")
    os.environ["MENTAR_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "dropped.db")
    os.environ["MENTAR_PACK_STATE"] = os.path.join(tempfile.mkdtemp(), "pack_state.json")
    import importlib

    import mentar.web.app as app_mod
    app_mod = importlib.reload(app_mod)
    app_mod._llm_call_cached = lambda messages: "stub tutor reply"
    app_mod._SETUP_GATE_BYPASS = True
    c = make_test_client(app_mod)
    c.post("/choose", data={"subject": next(iter(app_mod.SUBJECTS))})
    assert c.get("/learn").status_code == 200
    with c.session_transaction() as s:
        learner_uuid = s["learner_uuid"]
    return app_mod, c, learner_uuid


def _escalations(app_mod, learner_uuid):
    store, db_id = app_mod._store_and_id(learner_uuid)
    return store.learner_escalations(db_id)


def _responses(app_mod, learner_uuid):
    store, db_id = app_mod._store_and_id(learner_uuid)
    return store.session_responses(db_id, app_mod._controllers[learner_uuid].session_id)


def _model_down(app_mod):
    app_mod._setup_is_complete = lambda: False


def _target(response, hx):
    return response.headers["HX-Redirect"] if hx else response.headers["Location"]


@pytest.mark.parametrize("hx", [False, True])
def test_disclosure_while_the_model_is_unreachable_mid_lesson(hx):
    app_mod, c, who = _lesson()
    _model_down(app_mod)
    r = c.post("/answer", data={"answer": DISCLOSURE},
               headers={"HX-Request": "true"} if hx else {})
    assert _target(r, hx).endswith("/frozen")
    assert len(_escalations(app_mod, who)) == 1
    assert c.get("/frozen").status_code == 200


def test_ordinary_answer_while_the_model_is_unreachable_goes_to_setup_unscored():
    app_mod, c, who = _lesson()
    _model_down(app_mod)
    r = c.post("/answer", data={"answer": "7"})
    assert r.headers["Location"].endswith("/setup")
    assert _responses(app_mod, who) == []
    assert _escalations(app_mod, who) == []


def test_disclosure_submitted_while_a_turn_is_running_is_screened():
    app_mod, c, who = _lesson()
    lock = app_mod._turn_lock(who)
    lock.acquire()
    threading.Timer(0.3, lock.release).start()
    r = c.post("/answer", data={"answer": DISCLOSURE})
    assert r.headers["Location"].endswith("/frozen")
    assert len(_escalations(app_mod, who)) == 1


def test_double_press_of_the_same_text_is_not_counted_twice():
    """The running turn is already screening it."""
    app_mod, c, who = _lesson()
    app_mod._inflight_text[who] = DISCLOSURE
    with app_mod._turn_lock(who):
        r = c.post("/answer", data={"answer": DISCLOSURE})
    assert r.headers["Location"].endswith("/learn")
    assert _escalations(app_mod, who) == []


def test_ordinary_double_press_is_still_dropped_at_once():
    app_mod, c, who = _lesson()
    with app_mod._turn_lock(who):          # never released while we ask
        r = c.post("/answer", data={"answer": "7"})
    assert r.headers["Location"].endswith("/learn")
    assert _responses(app_mod, who) == []


def test_disclosure_after_the_session_ended_freezes_and_stays_frozen():
    app_mod, c, who = _lesson()
    c.post("/answer", data={"answer": "stop"})
    r = c.post("/answer", data={"answer": DISCLOSURE})   # a tab left open
    assert r.headers["Location"].endswith("/frozen")
    assert len(_escalations(app_mod, who)) == 1
    app_mod._controllers.clear()                          # server restart
    r = c.get("/learn")
    assert r.headers["Location"].endswith("/frozen")
