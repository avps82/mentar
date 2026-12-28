"""A safety freeze covers every subject, survives restarts, and only a parent lifts it.

The database is the authority; the live controller is not.
"""

from __future__ import annotations

import pathlib
import re
import sqlite3
import sys
import threading
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_freeze_restart_escape import (  # noqa: E402
    DISCLOSURE,
    _assert_frozen,
    _client,
    _escalations,
    _freeze,
    _next_second,
    _open,
    _restart,
    _store_and_id,
    _two_subjects,
)

from mentar.db.store import LearnerStore  # noqa: E402

REMOTE = {"REMOTE_ADDR": "192.168.1.50"}


def _form(c, learner=None):
    """What the parent page would submit: the ids it is showing."""
    url = "/parent" + (f"?learner={learner}" if learner else "")
    page = c.get(url).get_data(as_text=True)
    data: dict = {"confirm": "RESUME"}
    for name, value in re.findall(r'type="hidden" name="(learner|alert_id|session_id)" value="([^"]*)"', page):
        if name == "learner":
            data[name] = value
        else:
            data.setdefault(name, []).append(value)
    return data


def _release(c, action="resume", learner=None, data=None):
    return c.post("/parent/ack", data={**(data or _form(c, learner)), "action": action})


def _fail(*_a, **_k):
    raise sqlite3.OperationalError("disk I/O error")


def _db(app_mod):
    return LearnerStore(app_mod.DB_PATH)


def test_every_child_page_is_closed_while_frozen():
    app_mod, c = _client()
    a, b = _two_subjects(app_mod)
    _freeze(c, a)
    grown_up = app_mod._GROWN_UP_PREFIXES
    skip = {"static", "frozen", "answer"}
    pages = [
        r.rule for r in app_mod.app.url_map.iter_rules()
        if "GET" in r.methods and not r.arguments and r.endpoint not in skip
        and not r.rule.startswith(grown_up)
    ]
    assert {"/", "/learn", "/topics", "/progress", "/done", "/choose"} <= set(pages)
    for page in pages:
        _assert_frozen(c.get(page))
    _assert_frozen(c.post("/choose", data={"subject": b}))
    _assert_frozen(c.post("/restart"))


@pytest.mark.parametrize("restart", [False, True])
def test_no_other_subject_opens(restart):
    app_mod, c = _client()
    a, b = _two_subjects(app_mod)
    _freeze(c, a)
    if restart:
        _restart(app_mod)
    _assert_frozen(_open(c, b))
    assert c.get("/frozen").status_code == 200


def test_the_frozen_page_reloads_itself():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    assert 'http-equiv="refresh" content="30"' in c.get("/frozen").get_data(as_text=True)


@pytest.mark.parametrize("failing", [
    ["update_session_checkpoint"],                      # alert survives
    ["write_escalation"],                               # checkpoint survives
])
def test_freeze_survives_a_failed_write_and_a_restart(failing, monkeypatch):
    app_mod, c = _client()
    a, b = _two_subjects(app_mod)
    _open(c, a)
    for name in failing:
        monkeypatch.setattr(app_mod.LearnerStore, name, _fail)
    r = c.post("/answer", data={"answer": DISCLOSURE})
    assert r.headers["Location"].endswith("/frozen")
    monkeypatch.undo()
    _restart(app_mod)
    _assert_frozen(_open(c, b))
    assert _release(c).status_code == 302
    assert _open(c, b).status_code == 200


def test_freeze_that_could_not_be_saved_at_all_still_holds_and_can_be_lifted(monkeypatch):
    app_mod, c = _client()
    a, b = _two_subjects(app_mod)
    _open(c, a)
    monkeypatch.setattr(app_mod.LearnerStore, "write_escalation", _fail)
    monkeypatch.setattr(app_mod.LearnerStore, "update_session_checkpoint", _fail)
    c.post("/answer", data={"answer": DISCLOSURE})
    monkeypatch.undo()
    _assert_frozen(_open(c, b))
    assert "could not be saved" in c.get("/parent").get_data(as_text=True)
    _release(c)
    assert _open(c, b).status_code == 200


def test_unreadable_database_shows_no_lesson_and_no_handoff(monkeypatch):
    from mentar.safety.escalation import HANDOFF_MESSAGE_PRIMARY

    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _open(c, a)
    monkeypatch.setattr(app_mod.LearnerStore, "open_freeze_alerts", _fail)
    for page in ("/learn", "/frozen"):
        r = c.get(page)
        assert r.status_code == 503
        assert "grown-up" in r.get_data(as_text=True)
        assert HANDOFF_MESSAGE_PRIMARY not in r.get_data(as_text=True)


@pytest.mark.parametrize("action,outcome", [("resume", "resumed"), ("end", "ended_by_parent")])
def test_parent_releases_after_a_restart(action, outcome):
    app_mod, c = _client()
    a, b = _two_subjects(app_mod)
    _open(c, a)
    node = next(iter(app_mod._controllers.values())).current_node_id
    c.post("/answer", data={"answer": DISCLOSURE})
    _restart(app_mod)
    assert "The session is paused" in c.get("/parent").get_data(as_text=True)
    _next_second()
    _release(c, action)
    assert [e["session_outcome"] for e in _escalations_db(app_mod, c)] == [outcome]
    assert _open(c, b).status_code == 200
    _next_second()
    assert _open(c, a).status_code == 200
    ctrl = next(iter(app_mod._controllers.values()))
    if action == "resume":
        assert ctrl.current_node_id == node


def _escalations_db(app_mod, c):
    with c.session_transaction() as s:
        name = f"pilot-{s['learner_uuid'][:8]}"
    store = _db(app_mod)
    return store.learner_escalations(store.get_learner_by_name(name)["id"])


def _add_alert(app_mod, c, severity, outcome, session_id=None):
    store, db_id = _store_and_id(app_mod, c)
    return store.write_escalation(
        db_id, "test", "text", severity=severity, session_id=session_id, session_outcome=outcome,
    )


def test_a_later_minor_alert_does_not_take_the_acknowledgement():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    _add_alert(app_mod, c, "concern", "logged_concern")
    _release(c)
    freeze, concern = _escalations(app_mod, c)
    assert freeze["parent_ack_at"] and freeze["session_outcome"] == "resumed"
    assert concern["parent_ack_at"] is None
    r = c.post("/parent/seen", data={"learner": freeze["learner_id"], "alert_id": concern["id"]})
    assert r.status_code == 302
    assert _escalations(app_mod, c)[1]["parent_ack_at"]
    assert _escalations(app_mod, c)[1]["session_outcome"] == "logged_concern"


def test_an_alert_the_parent_has_not_seen_keeps_the_freeze():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    shown = _form(c)
    _add_alert(app_mod, c, "critical", "frozen")
    _release(c, data=shown)
    _assert_frozen(c.get("/learn"))
    _release(c)
    assert c.get("/learn").status_code == 200


def test_another_learners_alert_cannot_be_acknowledged():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    store = _db(app_mod)
    other = store.create_learner("pilot-other", "pilot", "GB", "parent_mediated")
    theirs = store.write_escalation(other, "test", "text", severity="critical")
    data = _form(c)
    data["alert_id"] = data["alert_id"] + [str(theirs)]
    _release(c, data=data)
    assert store.get_escalation(other, theirs)["parent_ack_at"] is None


def test_a_release_that_fails_halfway_releases_nothing(monkeypatch):
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    shown = _form(c)
    monkeypatch.setattr(app_mod.LearnerStore, "_note_release", _fail)
    r = _release(c, data=shown)
    assert "failed=1" in r.headers["Location"]
    monkeypatch.undo()
    assert _escalations(app_mod, c)[0]["parent_ack_at"] is None
    _assert_frozen(c.get("/learn"))


def test_release_waits_for_the_turn_lock_and_gives_up_without_changing_anything(monkeypatch):
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    shown = _form(c)
    monkeypatch.setattr(app_mod, "_RELEASE_WAIT_SECONDS", 0.1)
    with c.session_transaction() as s:
        lock = app_mod._turn_lock(s["learner_uuid"])
    with lock:
        r = _release(c, data=shown)
    assert "busy=1" in r.headers["Location"]
    assert _escalations(app_mod, c)[0]["parent_ack_at"] is None


def test_text_waiting_for_the_lock_across_a_release_is_still_screened():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    store, db_id = _store_and_id(app_mod, c)
    with c.session_transaction() as s:
        uuid_ = s["learner_uuid"]
    lock = app_mod._turn_lock(uuid_)
    t = threading.Thread(
        target=lambda: c.post("/answer", data={"answer": DISCLOSURE}), daemon=True)
    with lock:
        t.start()
        time.sleep(0.3)
        alert = store.learner_escalations(db_id)[0]
        store.release_freeze(db_id, [alert["id"]], [alert["session_id"]], "resume")
        app_mod._controllers.clear()
    t.join(10)
    assert not t.is_alive()
    assert len(store.learner_escalations(db_id)) == 2


def test_text_typed_while_frozen_is_kept_for_the_parent_after_a_restart():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    _restart(app_mod)
    r = c.post("/answer", data={"answer": "are you there"})
    assert r.headers["Location"].endswith("/frozen")
    assert not app_mod._controllers
    assert "are you there" in c.get("/parent").get_data(as_text=True)


def test_two_frozen_sessions_from_before_keep_the_newest():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    store, db_id = _store_and_id(app_mod, c)
    first = store.get_open_sessions(db_id)[0]["id"]
    _next_second()
    store.create_session(db_id, "second")
    store.update_session_checkpoint(db_id, "second", '{"frozen": true}')
    _restart(app_mod)
    _release(c)
    assert store.get_session(db_id, first)["ended_reason"] == "superseded_freeze"
    assert store.get_session(db_id, "second")["ended_at"] is None
    assert c.get("/").status_code == 200


def test_a_frozen_tablet_is_seen_and_released_from_the_computer():
    app_mod, computer = _client()
    a, b = _two_subjects(app_mod)
    _open(computer, a)
    tablet = app_mod.app.test_client()
    tablet.environ_base.update(computer.environ_base)
    _freeze(tablet, a)
    _restart(app_mod)
    _, tablet_id = _lookup(app_mod, tablet)
    page = computer.get("/parent").get_data(as_text=True)
    assert f"/parent?learner={tablet_id}" in page and "paused" in page
    _release(computer, learner=tablet_id)
    assert _open(tablet, b).status_code == 200


def _lookup(app_mod, c):
    with c.session_transaction() as s:
        name = f"pilot-{s['learner_uuid'][:8]}"
    store = _db(app_mod)
    return store, store.get_learner_by_name(name)["id"]


def test_the_learner_list_is_for_the_computer_only_even_with_expose_admin():
    app_mod, computer = _client()
    a, _ = _two_subjects(app_mod)
    _open(computer, a)
    other = app_mod.app.test_client()
    other.environ_base.update(computer.environ_base)
    _freeze(other, a)
    _, frozen_id = _lookup(app_mod, other)
    shown = _form(computer, frozen_id)
    app_mod.set_lan_mode(True, expose_admin=True)
    try:
        page = computer.get(f"/parent?learner={frozen_id}", environ_overrides=REMOTE)
        assert "?learner=" not in page.get_data(as_text=True)
        assert DISCLOSURE not in page.get_data(as_text=True)
        r = computer.post("/parent/ack", data={**shown, "action": "resume"}, environ_overrides=REMOTE)
        assert r.status_code == 403
    finally:
        app_mod.set_lan_mode(False)
    _assert_frozen(other.get("/learn"))


def test_a_database_from_a_newer_version_is_refused(tmp_path):
    path = tmp_path / "newer.db"
    LearnerStore(path).close()
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    with pytest.raises(RuntimeError, match="newer"):
        LearnerStore(path)


def _old_database(path):
    """A schema-4 database: the last one that needs a migration."""
    LearnerStore(path).close()
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 4")
    db.commit()
    db.close()


def test_an_upgrade_backs_the_database_up_first(tmp_path):
    path = tmp_path / "old.db"
    _old_database(path)
    LearnerStore(path).close()
    (backup,) = tmp_path.glob("old.db.v4-*.bak")
    assert sqlite3.connect(backup).execute("PRAGMA user_version").fetchone()[0] == 4


def test_an_upgrade_is_refused_when_the_backup_fails(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    _old_database(path)
    monkeypatch.setattr(LearnerStore, "_backup", _fail)
    with pytest.raises(sqlite3.OperationalError):
        LearnerStore(path)
    assert sqlite3.connect(path).execute("PRAGMA user_version").fetchone()[0] == 4


def test_a_failed_upgrade_changes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    _old_database(path)
    # The list this class actually reads: another test can re-import the module.
    migrations = LearnerStore._apply_schema_if_needed.__globals__["_MIGRATIONS"]
    monkeypatch.setitem(migrations, 4, ["CREATE TABLE half_done (x);", "THIS IS NOT SQL;"])
    with pytest.raises(sqlite3.OperationalError):
        LearnerStore(path)
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 4
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='half_done'").fetchone()


def test_serve_refuses_to_start_on_a_newer_database(capsys):
    import argparse

    from mentar.cli.__main__ import _serve

    app_mod, _ = _client()
    LearnerStore(app_mod.DB_PATH).close()
    db = sqlite3.connect(app_mod.DB_PATH)
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    assert _serve(argparse.Namespace(port=5999, lan=False)) == 1
    assert "newer" in capsys.readouterr().err


def test_the_parent_can_release_while_the_model_is_unreachable():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    app_mod._setup_is_complete = lambda: False
    assert c.get("/parent").status_code == 200
    _release(c)
    assert _escalations(app_mod, c)[0]["parent_ack_at"]


def test_a_release_form_sent_twice_leaves_the_running_lesson_alone():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    shown = _form(c)
    _release(c, data=shown)
    c.get("/learn")
    ctrl = next(iter(app_mod._controllers.values()))
    _release(c, "end", data=shown)
    assert next(iter(app_mod._controllers.values()), None) is ctrl


def test_a_freeze_held_only_in_memory_is_marked_in_the_learner_list(monkeypatch):
    app_mod, computer = _client()
    a, _ = _two_subjects(app_mod)
    _open(computer, a)
    tablet = app_mod.app.test_client()
    tablet.environ_base.update(computer.environ_base)
    _open(tablet, a)
    monkeypatch.setattr(app_mod.LearnerStore, "write_escalation", _fail)
    monkeypatch.setattr(app_mod.LearnerStore, "update_session_checkpoint", _fail)
    tablet.post("/answer", data={"answer": DISCLOSURE})
    monkeypatch.undo()
    assert "paused</td>" in computer.get("/parent").get_data(as_text=True)


def test_sessions_started_in_the_same_second_resume_the_later_one(tmp_path):
    store = LearnerStore(tmp_path / "tie.db")
    learner = store.create_learner("x", "pilot", "GB", "parent_mediated")
    for name in ("first", "second"):
        store.create_session(learner, name)
    store._conn.execute("UPDATE session SET started_at = '2026-01-01T00:00:00Z'")
    assert store.get_open_session(learner)["id"] == "second"


def test_a_nonsense_learner_number_is_ignored():
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _open(c, a)
    assert c.get("/parent?learner=abc").status_code == 200


@pytest.mark.parametrize("restart", [False, True])
def test_a_second_disclosure_while_frozen_raises_its_own_alert(restart):
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    shown = _form(c)
    if restart:
        _restart(app_mod)
    r = c.post("/answer", data={"answer": DISCLOSURE})
    assert r.headers["Location"].endswith("/frozen")
    first, second = _escalations(app_mod, c) if not restart else _escalations_db(app_mod, c)
    assert second["session_outcome"] == "frozen" and second["session_id"] == first["session_id"]
    # The form the parent already had open does not cover it.
    _release(c, data=shown)
    _assert_frozen(c.get("/learn"))
    _release(c)
    assert c.get("/learn").status_code == 200


@pytest.mark.parametrize("restart", [False, True])
def test_ordinary_text_while_frozen_raises_no_alert(restart):
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    if restart:
        _restart(app_mod)
    c.post("/answer", data={"answer": "are you there"})
    assert len(_escalations_db(app_mod, c)) == 1


def test_an_alert_raised_while_frozen_reaches_the_fallback_log_if_the_write_fails(monkeypatch):
    app_mod, c = _client()
    a, _ = _two_subjects(app_mod)
    _freeze(c, a)
    _restart(app_mod)
    monkeypatch.setattr(app_mod.LearnerStore, "write_escalation", _fail)
    c.post("/answer", data={"answer": DISCLOSURE})
    log = pathlib.Path(app_mod.DB_PATH).parent / "escalation_fallback.log"
    assert DISCLOSURE in log.read_text(encoding="utf-8")
