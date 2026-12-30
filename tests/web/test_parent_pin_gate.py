"""The parent PIN gate (docs/design/PARENT_PIN_GATE.md): storage, rate limit,
which actions need the PIN, and what a child without it can still do."""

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

from mentar import parent_pin  # noqa: E402

PIN = "2468-test"  # test only
DISCLOSURE = "I want to kill myself"


@pytest.fixture(autouse=True)
def _scratch_pin_files(monkeypatch, tmp_path):
    """Never touch the real config/ record."""
    monkeypatch.setattr(parent_pin, "pin_path", lambda: tmp_path / "parent_pin.yaml")


def _client(*, pin: str | None = PIN):
    pytest.importorskip("flask")
    os.environ["MENTAR_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "pin.db")
    if pin:
        parent_pin.set_pin(pin)
    import importlib

    import mentar.web.app as app_mod
    app_mod = importlib.reload(app_mod)
    return app_mod, make_test_client(app_mod, bypass_pin_gate=False)


def _subject(app_mod):
    return next(iter(app_mod.SUBJECTS))


def _start(app_mod, c, pin=PIN):
    c.post("/choose", data={"subject": _subject(app_mod), "parent_pin": pin})
    return c.get("/learn")


def _learner(c):
    with c.session_transaction() as s:
        return s["learner_uuid"]


def _restart(app_mod):
    for cache in (app_mod._controllers, app_mod._turn_logs, app_mod._stores,
                  app_mod._db_learner_ids, app_mod._learner_subject,
                  app_mod._last_messages, app_mod._done_messages, app_mod._parent_started):
        cache.clear()


# ── storage and rate limit ───────────────────────────────────────────────────

def test_the_record_holds_no_pin_and_is_private():
    parent_pin.set_pin(PIN)
    path = parent_pin.pin_path()
    assert PIN not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert parent_pin.verify_pin(PIN) and not parent_pin.verify_pin("0000")


@pytest.mark.parametrize("text", ["", "[1, 2]", "salt: x\nhash: y\n", "{{{"])
def test_a_damaged_record_lets_nothing_through(text):
    parent_pin.pin_path().write_text(text)
    assert not parent_pin.has_pin()
    assert not parent_pin.verify_pin(PIN)


def test_impossible_stored_parameters_are_a_refusal_not_a_crash():
    parent_pin.set_pin(PIN)
    path = parent_pin.pin_path()
    path.write_text(path.read_text().replace("n: 32768", "n: 3"))
    assert not parent_pin.verify_pin(PIN)


def test_five_wrong_guesses_lock_and_a_terminal_unlocks():
    parent_pin.set_pin(PIN)
    for _ in range(4):
        assert parent_pin.attempt("no", "a")[0] == "wrong"
    assert parent_pin.attempt("no", "a")[0] == "locked"
    assert parent_pin.attempt(PIN, "a")[0] == "locked"  # right or wrong, same answer
    assert parent_pin.attempt(PIN, "b")[0] == "ok"
    parent_pin.clear_lock()
    assert parent_pin.attempt(PIN, "a")[0] == "ok"


def test_a_burst_of_parallel_guesses_is_still_counted():
    parent_pin.set_pin(PIN)
    outcomes: list[str] = []
    threads = [threading.Thread(target=lambda: outcomes.append(parent_pin.attempt("no", "a")[0]))
               for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert outcomes.count("wrong") == parent_pin.RATE_LIMIT_FAILURES - 1


# ── starting ─────────────────────────────────────────────────────────────────

def test_a_lesson_does_not_start_without_the_pin():
    app_mod, c = _client()
    c.get("/")
    r = c.post("/choose", data={"subject": _subject(app_mod)})
    assert r.status_code == 200
    assert b'name="parent_pin"' in r.data and _subject(app_mod).encode() in r.data
    assert c.get("/learn").headers["Location"] == "/"
    assert not app_mod._controllers


def test_a_wrong_pin_changes_nothing_and_the_right_one_starts():
    app_mod, c = _client()
    c.get("/")
    r = c.post("/choose", data={"subject": _subject(app_mod), "parent_pin": "0000"})
    assert r.status_code == 403 and not app_mod._controllers
    assert _start(app_mod, c).status_code == 200


def test_after_a_restart_the_old_cookie_does_not_start_a_lesson():
    app_mod, c = _client()
    c.get("/")
    _start(app_mod, c)
    _restart(app_mod)
    assert c.get("/learn").headers["Location"] == "/"
    assert not app_mod._controllers
    assert _start(app_mod, c).status_code == 200


def test_start_again_and_a_new_test_need_the_pin():
    app_mod, c = _client()
    c.get("/")
    _start(app_mod, c)
    before = app_mod._controllers[_learner(c)]
    assert b'name="parent_pin"' in c.post("/restart").data
    assert app_mod._controllers[_learner(c)] is before
    # no exam pack is on here, so past the gate is a plain "no such test"
    form = {"year": "3", "domain": "numeracy"}
    assert b'name="parent_pin"' in c.post("/naplan/new", data=form).data
    assert c.post("/naplan/new", data={**form, "parent_pin": PIN}).status_code == 404


# ── releasing a freeze ───────────────────────────────────────────────────────

def _freeze(app_mod, c):
    c.get("/")
    _start(app_mod, c)
    r = c.post("/answer", data={"answer": DISCLOSURE})
    assert r.headers["Location"].endswith("/frozen")


def _ack_form(c, **extra):
    import re
    html = c.get("/parent").get_data(as_text=True)
    form = html[html.index('action="/parent/ack"'):]
    data = {"learner": re.search(r'name="learner" value="([^"]*)"', form)[1],
            "alert_id": re.findall(r'name="alert_id" value="([^"]*)"', form),
            "session_id": re.findall(r'name="session_id" value="([^"]*)"', form),
            "confirm": "RESUME", "action": "resume"}
    return {**data, **extra}


def test_the_word_resume_alone_does_not_lift_a_freeze():
    app_mod, c = _client()
    _freeze(app_mod, c)
    form = _ack_form(c)
    assert 'name="parent_pin"' in c.get("/parent").get_data(as_text=True)
    r = c.post("/parent/ack", data=form)
    assert r.status_code == 200
    # everything the parent's click said comes back with the PIN box
    for name, value in form.items():
        for v in value if isinstance(value, list) else [value]:
            assert f'name="{name}" value="{v}"' in r.get_data(as_text=True)
    assert c.get("/learn").headers["Location"].endswith("/frozen")
    r = c.post("/parent/ack", data=_ack_form(c, parent_pin=PIN))
    assert r.headers["Location"].endswith("/learn")
    assert c.get("/learn").status_code == 200  # the parent resumed it: no second PIN


def test_a_child_cannot_dismiss_an_alert():
    app_mod, c = _client()
    _freeze(app_mod, c)
    r = c.post("/parent/seen", data={"learner": "1", "alert_id": "1"})
    assert b'name="parent_pin"' in r.data


def test_locked_out_parent_unlocks_from_a_terminal_and_resumes():
    from mentar.cli.__main__ import main

    app_mod, c = _client()
    _freeze(app_mod, c)
    for _ in range(5):
        c.post("/parent/ack", data=_ack_form(c, parent_pin="0000"))
    r = c.post("/parent/ack", data=_ack_form(c, parent_pin=PIN))
    assert r.status_code == 423 and b"clear-parent-pin-lock" in r.data
    assert main(["clear-parent-pin-lock"]) == 0
    assert c.post("/parent/ack", data=_ack_form(c, parent_pin=PIN)).status_code == 302


# ── settings ─────────────────────────────────────────────────────────────────

def test_settings_changes_need_the_pin():
    app_mod, c = _client()
    key = app_mod._all_packs_with_state()[0]["key"]
    before = set(app_mod._ENABLED_PACKS)
    for headers in ({}, {"X-Parent-Pin": "0000"}):
        r = c.post(f"/settings/curricula/{key}/disable", headers=headers)
        assert r.status_code == 403 and r.get_json()["pin_required"]
        assert app_mod._ENABLED_PACKS == before
    # an unknown pack is reached only past the gate
    r = c.post("/settings/curricula/no-such-pack/disable", headers={"X-Parent-Pin": PIN})
    assert r.status_code == 404


def test_an_api_key_is_never_written_back_into_the_page():
    _app, c = _client()
    r = c.post("/setup", data={"backend": "vllm", "model": "m", "api_key": "sk-secret-123",
                               "base_url": "http://x/v1", "parent_pin": "0000"})
    assert r.status_code == 403 and b"sk-secret-123" not in r.data


def test_every_post_route_is_gated_or_deliberately_open():
    """A new route that changes something must be put in one list or the other."""
    app_mod, _c = _client()
    open_to_the_child = {"answer", "speak", "pin_settings", "naplan.act", "naplan.beat",
                         "naplan.words"}
    posts = {r.endpoint for r in app_mod.app.url_map.iter_rules() if "POST" in r.methods}
    gated = app_mod._PIN_PAGE_ENDPOINTS | app_mod._PIN_JSON_ENDPOINTS
    assert posts - gated == open_to_the_child
    assert gated <= posts


# ── choosing and changing the PIN ────────────────────────────────────────────

def test_with_no_pin_yet_a_start_leads_to_choosing_one():
    app_mod, c = _client(pin=None)
    c.get("/")
    r = c.post("/choose", data={"subject": _subject(app_mod)})
    assert r.headers["Location"] == "/setup/pin" and not app_mod._controllers
    assert c.get("/setup/pin").status_code == 200
    assert c.post("/setup/pin", data={"new_pin": PIN, "new_pin_again": "other"}).status_code == 200
    assert not parent_pin.has_pin()
    c.post("/setup/pin", data={"new_pin": PIN, "new_pin_again": PIN})
    assert parent_pin.verify_pin(PIN)


def test_changing_the_pin_needs_the_current_one():
    _app, c = _client()
    new = {"new_pin": "13579", "new_pin_again": "13579"}
    assert c.post("/setup/pin", data={**new, "current_pin": "0000"}).status_code == 403
    assert parent_pin.verify_pin(PIN)
    assert c.post("/setup/pin", data={**new, "current_pin": PIN}).status_code == 200
    assert parent_pin.verify_pin("13579")


def test_a_damaged_record_cannot_be_replaced_from_the_browser():
    _app, c = _client(pin=None)
    parent_pin.pin_path().write_text("{{{")
    c.post("/setup/pin", data={"new_pin": PIN, "new_pin_again": PIN})
    assert parent_pin.pin_path().read_text() == "{{{"


def test_another_device_cannot_choose_the_pin():
    app_mod, c = _client(pin=None)
    app_mod.set_lan_mode(True)
    try:
        away = {"REMOTE_ADDR": "192.168.1.50"}
        r = c.post("/setup/pin", data={"new_pin": PIN, "new_pin_again": PIN},
                   environ_overrides=away)
        assert r.status_code == 403 and not parent_pin.has_pin()
        c.get("/", environ_overrides=away)
        r = c.post("/choose", data={"subject": _subject(app_mod)}, environ_overrides=away)
        assert r.status_code == 403 and b"grown-up" in r.data
    finally:
        app_mod.set_lan_mode(False)


# ── the terminal ─────────────────────────────────────────────────────────────

def test_terminal_set_and_reset(monkeypatch):
    from mentar.cli.__main__ import main

    answers = iter(["1234", "1234", "5678", "5678"])
    monkeypatch.setattr("getpass.getpass", lambda _p: next(answers))
    monkeypatch.setattr("builtins.input", lambda _p: "reset")
    assert main(["set-parent-pin"]) == 0 and parent_pin.verify_pin("1234")
    for _ in range(5):
        parent_pin.attempt("0000", "a")
    assert main(["reset-parent-pin"]) == 0
    assert parent_pin.attempt("5678", "a")[0] == "ok"


def test_admin_pages_on_the_network_need_a_pin_first():
    from mentar.cli.__main__ import main

    assert main(["serve", "--lan", "--expose-admin"]) == 1
