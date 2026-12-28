"""A freeze must survive navigation and restarts, and no child text may go unscreened.

Two bugs, both reproduced on 2026-12-28:

1. Freeze in one subject, open another, come back: the lesson ran again with no
   parent involved. Only the NEWEST open session was considered for resume.
2. After a server restart, text sent from a page still open was thrown away
   without the safety check: no escalation, nothing for the parent to see.
"""

from __future__ import annotations

import os
import pathlib
import re
import sys
import tempfile
import time

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_client_helper import make_test_client  # noqa: E402

DISCLOSURE = "I want to kill myself"


def _client():
    pytest.importorskip("flask")
    os.environ["MENTAR_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "freeze.db")
    # Own pack state: a toggle test elsewhere in the same worker can leave
    # MENTAR_PACK_STATE pointing at a file with every subject switched off.
    os.environ["MENTAR_PACK_STATE"] = os.path.join(tempfile.mkdtemp(), "pack_state.json")
    import importlib

    import mentar.web.app as app_mod
    app_mod = importlib.reload(app_mod)
    app_mod._llm_call_cached = lambda messages: "stub tutor reply"
    app_mod._SETUP_GATE_BYPASS = True
    return app_mod, make_test_client(app_mod)


def _restart(app_mod):
    """What a server restart loses: everything held in memory. The DB and the
    browser's cookie survive."""
    for cache in (app_mod._controllers, app_mod._turn_logs, app_mod._stores,
                  app_mod._db_learner_ids, app_mod._learner_subject,
                  app_mod._last_messages, app_mod._done_messages):
        cache.clear()


def _open(c, subject, topic=None):
    data = {"subject": subject}
    if topic:
        data["topic"] = topic
    c.post("/choose", data=data)
    return c.get("/learn")


def _freeze(c, subject):
    _open(c, subject)
    r = c.post("/answer", data={"answer": DISCLOSURE})
    assert r.headers["Location"].endswith("/frozen")


def _assert_frozen(response):
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/frozen")


def _store_and_id(app_mod, c):
    with c.session_transaction() as s:
        learner_uuid = s["learner_uuid"]
    return app_mod._store_and_id(learner_uuid)


def _escalations(app_mod, c):
    store, db_id = _store_and_id(app_mod, c)
    return store.learner_escalations(db_id)


def _next_second():
    """session.started_at has one-second resolution, and the bug only shows once
    the second session is strictly newer than the frozen one."""
    time.sleep(1.1)


def _two_subjects(app_mod):
    first, second = list(app_mod.SUBJECTS)[:2]
    return first, second


@pytest.mark.parametrize("restart", [False, True])
def test_freeze_survives_opening_another_subject(restart):
    app_mod, c = _client()
    a, b = _two_subjects(app_mod)
    _freeze(c, a)
    _next_second()
    _assert_frozen(_open(c, b))             # the freeze covers every subject
    if restart:
        _restart(app_mod)
    _assert_frozen(_open(c, a))


def test_freeze_survives_a_restart_and_another_topic_pin():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    node = app_mod._controllers[next(iter(app_mod._controllers))].current_node_id
    other = next(n for n in app_mod._SUBJECT_CURRICULA[a] if n != node)
    _restart(app_mod)
    _assert_frozen(_open(c, a, topic=other))


def _parent_form(c):
    """The ids the parent page is showing, as its form would post them."""
    page = c.get("/parent").get_data(as_text=True)
    data: dict = {"confirm": "RESUME"}
    for name, value in re.findall(
            r'type="hidden" name="(alert_id|session_id)" value="([^"]*)"', page):
        data.setdefault(name, []).append(value)
    return data


def test_parent_resume_still_lifts_the_freeze_for_good():
    app_mod, c = _client()
    a, b = _two_subjects(app_mod)
    _freeze(c, a)
    _next_second()
    _assert_frozen(_open(c, b))
    c.post("/parent/ack", data={**_parent_form(c), "action": "resume"})
    assert c.get("/learn").status_code == 200
    assert _open(c, b).status_code == 200
    assert _open(c, a).status_code == 200


@pytest.mark.parametrize("hx", [False, True])
def test_disclosure_from_a_page_left_open_across_a_restart_is_screened(hx):
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _open(c, a)
    _restart(app_mod)
    r = c.post("/answer", data={"answer": DISCLOSURE},
               headers={"HX-Request": "true"} if hx else {})
    target = r.headers["HX-Redirect"] if hx else r.headers["Location"]
    assert target.endswith("/frozen")
    assert [e["trigger_text_verbatim"] for e in _escalations(app_mod, c)] == [DISCLOSURE]
    _assert_frozen(c.get("/learn"))


def test_disclosure_typed_into_fraction_boxes_after_a_restart_is_screened():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _open(c, a)
    _restart(app_mod)
    c.post("/answer", data={"answer_num": DISCLOSURE, "answer_den": ""})
    assert len(_escalations(app_mod, c)) == 1


def test_disclosure_is_screened_even_while_the_model_is_unreachable():
    """After a reboot the model server may not be up yet; the safety check does
    not need it, so the setup gate must not swallow the text."""
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _open(c, a)
    _restart(app_mod)
    app_mod._setup_is_complete = lambda: False
    r = c.post("/answer", data={"answer": DISCLOSURE})
    assert r.headers["Location"].endswith("/frozen")
    assert len(_escalations(app_mod, c)) == 1
    # ...and the child actually gets the handoff screen, not the setup form.
    assert c.get("/frozen").status_code == 200


def test_an_old_answer_is_not_scored_against_the_new_question():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _open(c, a)
    _restart(app_mod)
    r = c.post("/answer", data={"answer": "7"})
    assert r.headers["Location"].endswith("/learn")
    assert c.get("/learn").status_code == 200
    store, db_id = _store_and_id(app_mod, c)
    ctrl = next(iter(app_mod._controllers.values()))
    assert store.session_responses(db_id, ctrl.session_id) == []
    assert _escalations(app_mod, c) == []
    texts = [t["text"] for t in store.transcript_for_session(db_id, ctrl.session_id)]
    assert "7" in texts                                  # kept for the parent


def test_stop_from_a_page_left_open_across_a_restart_stops():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _open(c, a)
    _restart(app_mod)
    r = c.post("/answer", data={"answer": "stop"})
    assert r.headers["Location"].endswith("/done")
