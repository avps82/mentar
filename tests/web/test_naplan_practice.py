"""NAPLAN practice section: picker grouping, first-run opt-in, and a real tutored session.

The section is ordinary packs under curriculum/templates/AU_NAPLAN/ carrying
`section: naplan`; web/app.py groups them apart from the year groups. Everything here
drives the real request path.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "web"))

from test_curriculum_toggle import _client, _skip_if_no_flask  # noqa: E402

TARGET = "\U0001F3AF"
NUM5, CONV5 = "au_naplan_year5_numeracy", "au_naplan_year5_conventions"
NUM3 = "au_naplan_year3_numeracy"
MATHS5 = "au_acara_year5_maths"


def _groups(app_mod):
    return dict(app_mod.SUBJECT_GROUPS)


def test_naplan_packs_form_their_own_group_not_the_year_group():
    _skip_if_no_flask()
    app_mod, _c, _s = _client(enabled=[NUM5, CONV5, MATHS5])
    g = _groups(app_mod)
    assert g["NAPLAN practice (Australia)"] == [NUM5, CONV5], "numeracy before conventions"
    assert g["Year 5 (Australia)"] == [MATHS5], "NAPLAN packs must leave the plain year group"


def test_group_order_is_years_then_naplan_then_tryout():
    _skip_if_no_flask()
    app_mod, _c, _s = _client(enabled=[NUM5, "au_acara_year3_maths", "fractions"])
    labels = [label for label, _ in app_mod.SUBJECT_GROUPS]
    assert labels.index("Year 3 (Australia)") < labels.index("NAPLAN practice (Australia)") < labels.index("Try-out topics")


def test_naplan_group_sorts_by_year_then_domain():
    _skip_if_no_flask()
    keys = [CONV5, NUM5, NUM3, "au_naplan_year3_conventions"]
    app_mod, _c, _s = _client(enabled=keys)
    assert _groups(app_mod)["NAPLAN practice (Australia)"] == [
        "au_naplan_year3_numeracy", "au_naplan_year3_conventions", NUM5, CONV5]


def test_reading_follows_conventions_inside_a_year():
    _skip_if_no_flask()
    keys = ["au_naplan_year5_reading", CONV5, NUM5]
    app_mod, _c, _s = _client(enabled=keys)
    assert _groups(app_mod)["NAPLAN practice (Australia)"] == [NUM5, CONV5, "au_naplan_year5_reading"]


def test_reading_question_shows_the_passage_with_paragraph_breaks():
    """The passage is part of the question text; paragraph breaks must survive to the page."""
    _skip_if_no_flask()
    key = "au_naplan_year3_reading"
    _app, c, _s = _client(enabled=[key])
    c.post("/choose", data={"subject": key})
    body = c.get("/learn").get_data(as_text=True)
    q = body.split('class="question-text"')[1].split("</div>")[0]
    assert q.count("\n\n") >= 2, "paragraph breaks were lost"
    assert "^" not in q and "**" not in q, "the title must not show bold/exponent markers"


def test_no_naplan_group_when_no_naplan_pack_is_on():
    _skip_if_no_flask()
    app_mod, _c, _s = _client(enabled=[MATHS5])
    assert not any("NAPLAN" in label for label, _ in app_mod.SUBJECT_GROUPS)
    assert [label for label, _ in app_mod.SUBJECT_GROUPS] == ["Year 5 (Australia)"]


def test_unknown_section_value_fails_loudly(monkeypatch):
    _skip_if_no_flask()
    app_mod, _c, _s = _client(enabled=[NUM5])
    monkeypatch.setattr(app_mod, "KNOWN_SECTIONS", {})
    with pytest.raises(RuntimeError, match="KNOWN_SECTIONS"):
        app_mod._scan_enabled_templates()


def test_picker_shows_heading_icon_and_the_not_official_note():
    _skip_if_no_flask()
    _app, c, _s = _client(enabled=[NUM5, MATHS5])
    body = c.get("/").get_data(as_text=True)
    assert f"{TARGET} NAPLAN practice (Australia)" in body
    assert "Not official NAPLAN material" in body and "endorsed by ACARA" in body


def test_target_icon_marks_the_section_but_not_the_topic_jump_link():
    """The target means 'exam'. The per-tile jump link used it first and now uses a
    different glyph, so the two meanings cannot be confused."""
    _skip_if_no_flask()
    _app, c, _s = _client(enabled=[NUM5, MATHS5])
    body = c.get("/").get_data(as_text=True)
    assert f"{TARGET} Jump to a topic" not in body and "Jump to a topic" in body
    assert body.count(TARGET) == 1  # the NAPLAN heading only


def test_practice_tiles_keep_their_domain_icons():
    _skip_if_no_flask()
    app_mod, _c, _s = _client(enabled=[NUM5, CONV5])
    assert app_mod.SUBJECTS[NUM5]["icon"] == "\U0001F9EE" and app_mod.SUBJECTS[CONV5]["icon"] == "✏️"
    assert TARGET not in (app_mod.SUBJECTS[NUM5]["icon"], app_mod.SUBJECTS[CONV5]["icon"])


def test_settings_lists_naplan_packs_with_their_section():
    _skip_if_no_flask()
    _app, c, _s = _client()
    rows = {p["key"]: p for p in c.get("/settings/curricula").get_json()["curricula"]}
    assert rows[NUM5]["label"] == "NAPLAN practice: Numeracy — Year 5"
    assert rows[NUM5]["enabled"] is False, "NAPLAN packs are off on a fresh install"
    assert rows[MATHS5]["enabled"] is False


def test_bulk_year_enable_leaves_naplan_off_unless_ticked():
    _skip_if_no_flask()
    app_mod, c, _s = _client()
    r = c.post("/setup/curriculum", data={"country": "AU", "year_level": "Year 5"})
    assert r.status_code in (302, 303)
    assert MATHS5 in app_mod._ENABLED_PACKS
    assert NUM5 not in app_mod._ENABLED_PACKS and CONV5 not in app_mod._ENABLED_PACKS


def test_ticking_the_box_adds_naplan_for_that_year_only():
    _skip_if_no_flask()
    app_mod, c, _s = _client()
    r = c.post("/setup/curriculum", data={"country": "AU", "year_level": "Year 5", "add_sections": "1"})
    assert r.status_code in (302, 303)
    assert {NUM5, CONV5, MATHS5} <= app_mod._ENABLED_PACKS
    assert NUM3 not in app_mod._ENABLED_PACKS


def test_setup_page_offers_the_checkbox_only_for_years_that_have_naplan():
    _skip_if_no_flask()
    _app, c, _s = _client()
    body = c.get("/setup/curriculum").get_data(as_text=True)
    assert 'name="add_sections"' in body and "AU|Year 5" in body and "AU|Year 3" in body
    assert "AU|Year 4" not in body and "AU|Year 10" not in body


def test_setup_checkbox_works_without_javascript_and_does_not_overclaim():
    """The script hides the box for years without NAPLAN; the markup itself must not,
    or a parent without JavaScript can never tick it. And there is no timer in this
    practice, so the hint must not call it timed -- it must say it is not official."""
    _skip_if_no_flask()
    _app, c, _s = _client()
    body = c.get("/setup/curriculum").get_data(as_text=True)
    label = body[body.index('id="naplan-option"'):body.index("</label>", body.index('id="naplan-option"'))]
    assert "display:none" not in label.replace(" ", "")
    assert "timed" not in label.lower() and "not official" in label.lower()


@pytest.mark.parametrize("key", [NUM3, NUM5, CONV5, "au_naplan_year9_conventions", "au_naplan_year7_numeracy",
                                 "au_naplan_year3_reading", "au_naplan_year9_reading"])
def test_a_naplan_pack_runs_a_tutored_session(key):
    """/choose then /learn serves a real question from a NAPLAN node, and an answer is
    accepted -- the same path every other pack takes (the tutor itself is unchanged)."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[key])
    assert c.post("/choose", data={"subject": key}).status_code in (200, 302, 303)
    page = c.get("/learn")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "<form" in body and 'name="answer' in body or 'type="radio"' in body
    r = c.post("/answer", data={"answer": "A"}, headers={"HX-Request": "true"})
    assert r.status_code in (200, 302, 303)


def test_a_broken_reading_bank_stops_startup_not_the_lesson(monkeypatch):
    _skip_if_no_flask()
    app_mod, _c, _s = _client(enabled=["au_naplan_year3_reading"])
    monkeypatch.setattr(app_mod, "runtime_problems", lambda year: ["Year 3: 0 passages"])
    with pytest.raises(RuntimeError, match="reading passage bank"):
        app_mod._scan_enabled_templates()


def test_switching_on_a_reading_pack_with_a_broken_bank_reports_and_changes_nothing(monkeypatch):
    """At toggle time the same check runs inside _apply_pack_change: the parent gets the error
    in the toggle's response, the pack stays off, and the packs already on are still loaded
    (the scan clears SUBJECTS first, so a failed rollback would leave it half-empty)."""
    _skip_if_no_flask()
    app_mod, c, _s = _client(enabled=[NUM5])
    monkeypatch.setattr(app_mod, "runtime_problems",
                        lambda year: ["y3/x.yaml: missing body"] if year == 3 else [])
    r = c.post("/settings/curricula/au_naplan_year3_reading/enable")
    assert r.status_code == 400 and "reading passage bank" in r.get_json()["error"]
    assert "au_naplan_year3_reading" not in app_mod._ENABLED_PACKS
    assert set(app_mod.SUBJECTS) == {NUM5}


def test_setup_page_counts_the_packs_it_ships():
    _skip_if_no_flask()
    app_mod, c, _s = _client()
    body = c.get("/setup/curriculum").get_data(as_text=True)
    assert f"Mentar ships {len(app_mod._all_packs_with_state())} curriculum packs" in body


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
