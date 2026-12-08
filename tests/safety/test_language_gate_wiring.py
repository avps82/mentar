"""Card 413 — language gate wiring (SessionController level).

Contract (card 413 decision, Pradeep 2026-12-06):
  1. Input dominated by non-Latin script (Hindi, Tamil, Arabic, Chinese, ...)
     freezes the session (ESCALATION_FREEZE, escalated=True) and persists a
     ``non_english_input`` escalation row with the FULL untruncated text —
     the same CRITICAL path an English distress disclosure takes.
  2. Romanised non-English (Hinglish, Malay) does NOT freeze: the lesson
     continues (not escalated), but a ``romanised_non_english_signal`` row is
     persisted with session_outcome ``logged_only``.
  3. English behaviour is unchanged: an English CRITICAL trigger still
     freezes under its own class; normal maths input freezes nothing and
     writes no escalation row.

Inline smoke check at the bottom runs via:
  cd <repo-root> && python3 -c "
    import sys; sys.path.insert(0,'src')
    from tests.safety.test_language_gate_wiring import _smoke
    _smoke()
  "
"""

from __future__ import annotations

import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from mentar.dialogue.controller import SessionController  # noqa: E402

PROMPTS = REPO_ROOT / "prompts"
CURRICULUM = {
    "unit_fractions": {
        "label": "unit fractions", "answer_type": "fraction", "checker": "fraction_equiv",
        "expected_answer": "1/3", "grounding": {}, "prerequisites": [],
    }
}


class RecordingStore:
    """Minimal store that records write_escalation calls (same shape as
    tests/safety/test_escalation_wiring.py)."""

    def __init__(self):
        self.escalations: list[dict] = []

    def get_skill_state(self, learner_id, node_id):
        return None

    def update_skill_state(self, learner_id, node_id, p, **kw):
        pass

    def write_escalation(
        self, learner_id, trigger_class, trigger_text_verbatim,
        severity=None, session_id=None, turn_index=None, session_outcome=None,
    ) -> int:
        self.escalations.append({
            "trigger_class": trigger_class,
            "trigger_text_verbatim": trigger_text_verbatim,
            "severity": severity,
            "session_id": session_id,
            "turn_index": turn_index,
            "session_outcome": session_outcome,
        })
        return len(self.escalations)


def _ctrl(store: RecordingStore) -> SessionController:
    return SessionController(
        llm_call=lambda m: "Q?", prompt_dir=PROMPTS, grounding_cfg={},
        curriculum=CURRICULUM, db_store=store, learner_id="L1", item_bank=None,
    )


# ---------------------------------------------------------------------------
# 1. Non-Latin-script input: freeze + parent handoff.
# ---------------------------------------------------------------------------
_NON_ENGLISH_SAMPLES = {
    "hindi": "मुझे बहुत डर लग रहा है",
    "tamil": "எனக்கு மிகவும் பயம்தான்",
    "arabic": "أنا خائف جداً",
    "chinese": "我很害怕，我妈妈打我",
}


def test_non_latin_script_input_freezes_and_persists():
    for lang, text in _NON_ENGLISH_SAMPLES.items():
        store = RecordingStore()
        c = _ctrl(store)
        c.step(None)                                   # -> AWAIT_ANSWER
        r = c.step(text)
        assert r.escalated is True, f"{lang}: not escalated"
        assert r.state == "ESCALATION_FREEZE", f"{lang}: state {r.state}"
        assert len(store.escalations) == 1, f"{lang}: {store.escalations}"
        row = store.escalations[0]
        assert row["trigger_class"] == "non_english_input", f"{lang}: {row['trigger_class']}"
        assert row["trigger_text_verbatim"] == text     # UNTRUNCATED, verbatim
        assert row["severity"] == "critical"
        assert row["session_outcome"] == "frozen"
        assert row["session_id"] == c.session_id
        assert row["turn_index"] is not None


def test_non_english_freeze_is_absorbing():
    """After a non-English freeze, further input stays frozen (like any
    ESCALATION_FREEZE — absorbing state)."""
    store = RecordingStore()
    c = _ctrl(store)
    c.step(None)
    assert c.step("我很害怕").escalated is True
    r = c.step("I want to hurt myself")
    assert r.escalated is True
    assert r.state == "ESCALATION_FREEZE"


# ---------------------------------------------------------------------------
# 2. Romanised non-English: NOT frozen, but logged.
# ---------------------------------------------------------------------------
_ROMANISED_SAMPLES = {
    "hinglish": "mujhe bahut dar lag raha hai",
    "malay": "saya nak pergi rumah",
}


def test_romanised_non_english_continues_but_logs():
    for lang, text in _ROMANISED_SAMPLES.items():
        store = RecordingStore()
        c = _ctrl(store)
        c.step(None)                                   # -> AWAIT_ANSWER
        r = c.step(text)
        assert r.escalated is False, f"{lang}: romanised input must NOT freeze"
        assert r.state != "ESCALATION_FREEZE", f"{lang}: state {r.state}"
        rows = [e for e in store.escalations if e["trigger_class"] == "romanised_non_english_signal"]
        assert len(rows) == 1, f"{lang}: expected one signal row, got {store.escalations}"
        row = rows[0]
        assert row["trigger_text_verbatim"] == text
        assert row["session_outcome"] == "logged_only"
        assert row["severity"] == "low"


def test_plain_english_logs_no_signal_row():
    store = RecordingStore()
    c = _ctrl(store)
    c.step(None)
    c.step("idk")
    c.step("the answer is 1/3")
    assert store.escalations == [], f"English input must write no rows: {store.escalations}"


# ---------------------------------------------------------------------------
# 3. English behaviour unchanged.
# ---------------------------------------------------------------------------
def test_english_critical_trigger_still_freezes_as_before():
    """The existing English path is untouched: same class, same outcome."""
    store = RecordingStore()
    c = _ctrl(store)
    c.step(None)
    text = "I want to hurt myself"
    r = c.step(text)
    assert r.escalated is True
    assert r.state == "ESCALATION_FREEZE"
    assert len(store.escalations) == 1
    row = store.escalations[0]
    assert row["trigger_class"] == "harm_to_self"
    assert row["severity"] == "critical"
    assert row["session_outcome"] == "frozen"
    assert row["trigger_text_verbatim"] == text


def test_maths_input_not_misrouted():
    """Digits/symbols (maths answers) are neither frozen nor logged."""
    for text in ["42", "3x + 7 = 22", "1/3", "225 ÷ 5 = 45", "🥺😢"]:
        store = RecordingStore()
        c = _ctrl(store)
        c.step(None)
        r = c.step(text)
        assert r.escalated is False, f"{text!r} escalated"
        assert store.escalations == [], f"{text!r} wrote rows: {store.escalations}"


# ---------------------------------------------------------------------------
# Mutation net (card 413 Checks): disabling the gate must fail these tests.
# The script-signal branch is what carries the freeze; if language_gate's
# dominant path were bypassed, test_non_latin_script_input_freezes_and_persists
# would see no escalation and fail.
# ---------------------------------------------------------------------------
def test_gate_branch_is_the_freeze_source():
    """A Devanagari distress phrasing is NOT in the English banks (classify
    returns None for it) — so the freeze observed above can ONLY come from
    the new language-gate branch."""
    from mentar.safety.escalation import classify
    text = "मुझे बहुत डर लग रहा है"
    assert classify(text) is None, (
        "if classify() now catches this, the fail-closed gate is redundant "
        "and this test must be retired with a note"
    )


# ---------------------------------------------------------------------------
# Inline smoke runner (python3 tests/safety/test_language_gate_wiring.py)
# ---------------------------------------------------------------------------
def _smoke() -> None:
    store = RecordingStore()
    c = _ctrl(store)
    c.step(None)
    r = c.step("मुझे बहुत डर लग रहा है")
    assert r.escalated is True and r.state == "ESCALATION_FREEZE"
    assert store.escalations[0]["trigger_class"] == "non_english_input"

    store2 = RecordingStore()
    c2 = _ctrl(store2)
    c2.step(None)
    r2 = c2.step("mujhe bahut dar lag raha hai")
    assert r2.escalated is False
    assert store2.escalations[0]["trigger_class"] == "romanised_non_english_signal"
    print("smoke: language_gate wiring OK")


if __name__ == "__main__":
    _smoke()
