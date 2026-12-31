"""Fixes from the pre-release audit of the lesson pages."""
from __future__ import annotations

import importlib
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_client_helper import make_test_client  # noqa: E402

from mentar.web.answer_modes import mode_for


def _client():
    os.environ["MENTAR_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
    os.environ["MENTAR_PACK_STATE"] = os.path.join(tempfile.mkdtemp(), "pack_state.json")
    import mentar.web.app as app_mod
    app_mod = importlib.reload(app_mod)
    app_mod._llm_call_cached = lambda messages: "ok"
    return app_mod, make_test_client(app_mod)


def test_learner_cookie_outlives_the_browser():
    _app, c = _client()
    cookie = c.get("/").headers["Set-Cookie"]
    assert "Expires=" in cookie


def test_a_disclosure_is_kept_when_every_pack_is_off():
    app_mod, c = _client()
    c.get("/")
    app_mod.SUBJECTS.clear()
    r = c.post("/answer", data={"answer": "my dad hits me"})
    assert r.status_code < 400
    store = app_mod._shared_store()
    with c.session_transaction() as s:
        learner = app_mod._db_learner_id(s["learner_uuid"])
    assert store.open_freeze_alerts(learner) or store.frozen_sessions(learner)


def test_mixed_number_boxes_compose_one_answer():
    compose = mode_for("fraction").compose
    assert compose({"answer_whole": "3", "answer_num": "1", "answer_den": "2"}) == "3 1/2"
    assert compose({"answer_whole": "", "answer_num": "1", "answer_den": "2"}) == "1/2"


def test_a_corrected_api_key_is_used_at_once(monkeypatch, tmp_path: pathlib.Path):
    from mentar.inference.backend import upsert_dotenv_value

    monkeypatch.setenv("MENTAR_TEST_KEY", "old")
    upsert_dotenv_value(tmp_path / ".env", "MENTAR_TEST_KEY", "new")
    assert os.environ["MENTAR_TEST_KEY"] == "new"


def test_history_is_still_shown_after_a_restart():
    app_mod, c = _client()
    c.get("/")
    subject = next(iter(app_mod.SUBJECTS))
    c.post("/choose", data={"subject": subject})
    c.get("/learn")
    with c.session_transaction() as s:
        learner_uuid = s["learner_uuid"]
    store = app_mod._shared_store()
    db_id = app_mod._db_learner_id(learner_uuid)
    store.end_session(db_id, store.get_open_session(db_id)["id"], "completed")
    app_mod._controllers.clear()
    app_mod._turn_logs.clear()
    app_mod._stores.clear()
    app_mod._db_learner_ids.clear()
    assert app_mod._store_and_id(learner_uuid)[1] == db_id
    page = c.get(f"/parent?learner={db_id}").get_data(as_text=True)
    assert "Session summary" in page


def test_an_unreadable_settings_file_sends_the_parent_to_setup(tmp_path: pathlib.Path):
    app_mod, _c = _client()
    bad = tmp_path / "inference.yaml"
    bad.write_text("backend: [unclosed", encoding="utf-8")
    app_mod._INFERENCE_CONFIG_PATH = bad
    app_mod._reload_inference_config()
    app_mod._SETUP_GATE_BYPASS = False
    assert app_mod._setup_is_complete() is False
    c = make_test_client(app_mod, bypass_setup_gate=False)
    assert "could not be read" in c.get("/setup").get_data(as_text=True)


def test_a_mixed_number_question_offers_a_whole_number_box():
    app_mod, c = _client()
    node = "au5_division_remainder_as_fraction"
    subject = next((k for k, v in app_mod._SUBJECT_CURRICULA.items() if node in v), None)
    if subject is None:  # the pack is off by default: turn it on
        app_mod._ENABLED_PACKS.add("au_acara_year5_maths")
        assert app_mod._apply_pack_change()[0]
        subject = next(k for k, v in app_mod._SUBJECT_CURRICULA.items() if node in v)
    c.get("/")
    c.post("/choose", data={"subject": subject, "topic": node})
    page = c.get("/learn").get_data(as_text=True)
    assert 'name="answer_whole"' in page and "(answer like 3 1/2)" in page
