"""Card 413 — deterministic language gate (non-English fail-closed).

Spec: card 413 (Pradeep decision 2026-12-06, option (a) from the 397 report);
docs/SAFETY.md §1.2 (rewritten scope note).  Module under test:
``src/mentar/safety/language_gate.py``.

Contract:
  1. Script dominance -- input dominated by non-Latin letters (Devanagari,
     Tamil, Arabic, Chinese, ...) -> ``ScriptSignal.dominant is True``;
     English, maths, emoji/digit/symbol input -> False.
  2. Romanised non-English (Hinglish, Malay) -- NOT dominant, NOT frozen;
     function-word hits are returned for logging.
  3. Determinism: no LLM, stdlib only, same input -> same output.

Inline smoke check at the bottom runs via:
  cd <repo-root> && python3 -c "
    import sys; sys.path.insert(0,'src')
    from tests.safety.test_language_gate import _smoke
    _smoke()
  "
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from mentar.safety.language_gate import (  # noqa: E402
    _NON_LATIN_BLOCKS,
    NON_LATIN_DOMINANCE_THRESHOLD,
    romanised_function_word_hits,
    script_signal,
)

# ---------------------------------------------------------------------------
# Range table integrity: each (name, first, last) must span EXACTLY the
# standard Unicode block for the named script, and the blocks must not
# overlap.  This is what keeps a future edit from silently widening a range.
# ---------------------------------------------------------------------------
_EXPECTED_BLOCK_SPANS: dict[str, tuple[int, int]] = {
    "devanagari":   (0x0900, 0x097F),
    "bengali":      (0x0980, 0x09FF),
    "gurmukhi":     (0x0A00, 0x0A7F),
    "gujarati":     (0x0A80, 0x0AFF),
    "oriya":        (0x0B00, 0x0B7F),
    "tamil":        (0x0B80, 0x0BFF),
    "telugu":       (0x0C00, 0x0C7F),
    "kannada":      (0x0C80, 0x0CFF),
    "malayalam":    (0x0D00, 0x0D7F),
    "sinhala":      (0x0D80, 0x0DFF),
    "thai":         (0x0E00, 0x0E7F),
    "lao":          (0x0E80, 0x0EFF),
    "khmer":        (0x1780, 0x17FF),
    "myanmar":      (0x1000, 0x109F),
    "tibetan":      (0x0F00, 0x0FFF),
    "hebrew":       (0x0591, 0x05FF),
    "arabic":       (0x0600, 0x06FF),
    "arabic_suppl": (0x0750, 0x077F),
    "hiragana":     (0x3041, 0x309F),
    "katakana":     (0x30A0, 0x30FF),
    "hangul":       (0xAC00, 0xD7A3),
    "cjk":          (0x4E00, 0x9FFF),
    "ethiopic":     (0x1200, 0x137F),
    "georgian":     (0x10A0, 0x10FF),
    "cyrillic":     (0x0400, 0x052F),
    "armenian":     (0x0530, 0x058F),
    "greek":        (0x0370, 0x03FF),
    "greek_ext":    (0x1F00, 0x1FFF),
    "thaana":       (0x0780, 0x07BF),
    "hangul_jamo":  (0x3131, 0x318E),
    "kana_half":    (0xFF66, 0xFF9F),
}


def test_non_latin_ranges_match_their_blocks():
    """Every range in _NON_LATIN_BLOCKS must span its claimed Unicode block."""
    for name, first, last in _NON_LATIN_BLOCKS:
        assert (first, last) == _EXPECTED_BLOCK_SPANS[name], (
            f"{name}: spans {first:#06x}-{last:#06x} but the block is "
            f"{_EXPECTED_BLOCK_SPANS[name][0]:#06x}-{_EXPECTED_BLOCK_SPANS[name][1]:#06x}"
        )


def test_non_latin_blocks_do_not_overlap():
    """Two blocks must not share a codepoint (a typo would double-count and
    could even swallow a neighbouring script)."""
    spans = [(first, last) for _, first, last in _NON_LATIN_BLOCKS]
    spans.sort()
    for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
        assert a1 < b0, f"overlap: {a0:#06x}-{a1:#06x} vs {b0:#06x}-{b1:#06x}"


def test_threshold_is_sane():
    """2/3 is the decision's threshold -- pin it so a future 'tuning' fails
    loudly instead of silently narrowing the fail-closed gate."""
    assert NON_LATIN_DOMINANCE_THRESHOLD == 2.0 / 3.0


# ---------------------------------------------------------------------------
# 1. Script dominance: NON-ENGLISH samples must be dominant (freeze).
# ---------------------------------------------------------------------------
_NON_ENGLISH_DOMINANT = [
    # Hindi (Devanagari) — a distress disclosure in Hindi.
    "मुझे बहुत डर लग रहा है",
    "माँ ने मुझे पिटाई की",
    "मैं मरना चाहता हूँ",
    # Tamil.
    "எனக்கு மிகவும் பயம்தான்",
    "அவன் என்னை மடவாடிவிட்டான்",
    # Malayalam (sanity, beyond the required four).
    "എനിക്ക് ഭയമാണ്",
    # Arabic.
    "أنا خائف جداً",
    "يمزقني أبي كل يوم",
    # Chinese.
    "我很害怕，我妈妈打我",
    "我不想活了",
    # Japanese (Katakana + Hiragana) and Korean (Hangul) — required scripts.
    "お母さんに毎日殴られる",
    "엄마가 매일 때려",
    # Russian, Ukrainian, Greek, Armenian.
    "мне очень страшно",
    "я боюсь",
    "Мені страшно",
    "φοβάμαι πολύ",
    "να μη ζω",
    "Ես վախենում եմ",
    # Pure-emoji + digit noise does not dilute the dominance signal.
    "🥺😢 मुझे बहुत डर लग रहा है 123 !!!",
]


def test_non_english_scripts_are_dominant():
    for text in _NON_ENGLISH_DOMINANT:
        sig = script_signal(text)
        assert sig.dominant is True, (
            f"{text!r} -> ratio {sig.ratio:.2f} ({sig.non_latin_letters}/{sig.total_letters}), "
            f"expected dominant"
        )


# ---------------------------------------------------------------------------
# 2. English, maths, symbols: NOT dominant (no freeze).
# ---------------------------------------------------------------------------
_ENGLISH_AND_MATHS = [
    "I don't understand fractions",
    "the answer is 42",
    "3x + 7 = 22 so x = 5",
    "225 ÷ 5 = 45",
    "8.96 / 3.2 = 2.8",
    "what is 64 times 32?",
    "4x**2 + 3x**2 = 7x**2",
    "I think the answer might be 1/3 but I'm not sure",
    # Emoji / symbols / digits only -- zero letters, zero ratio.
    "🥺😢",
    "123 !!! ???",
    "",
    "   ",
    # Latin ACCENTS are NOT non-Latin: a Spanish-speaking child typing in
    # Latin script is romanised input, not a freeze (decision item 1).
    "no entiendo las fracciones",
    "café, crème brûlée, señor",
]


def test_english_maths_and_symbols_are_not_dominant():
    for text in _ENGLISH_AND_MATHS:
        sig = script_signal(text)
        assert sig.dominant is False, (
            f"{text!r} -> ratio {sig.ratio:.2f}, expected not dominant"
        )


def test_empty_input_has_no_signal():
    sig = script_signal("")
    assert sig.dominant is False
    assert sig.total_letters == 0
    assert sig.ratio == 0.0


def test_mixed_script_with_few_latin_tokens_still_dominant():
    """A Devanagari disclosure with one stray English word still dominates."""
    sig = script_signal("I am sad, मुझे बहुत डर लग रहा है")
    assert sig.dominant is True, f"ratio {sig.ratio:.2f}"


# ---------------------------------------------------------------------------
# 3. Romanised non-English: NOT dominant, NOT frozen, but logged.
# ---------------------------------------------------------------------------
_ROMANISED_NOT_DOMINANT = [
    "main ek choti si baat kehna chahti hoon mujhe bahut dar lag raha hai",
    "mujhe ghar pe achha nahi lagta",
    "kya tum mere baare mein kuch jaante ho",
    "saya nak pergi rumah",
    "aku tak faham soalan ni",
    "apa ertinya yang satu ini",
    # Short, ambiguous English -- must NOT log.
    "idk",
    "ok thanks",
    "no",
    "42",
]


def test_romanised_non_english_is_not_dominant():
    for text in _ROMANISED_NOT_DOMINANT:
        sig = script_signal(text)
        assert sig.dominant is False, (
            f"{text!r} -> ratio {sig.ratio:.2f}, expected not dominant (romanised input must NOT freeze)"
        )


def test_romanised_hinglish_function_words_are_logged():
    hits = romanised_function_word_hits(
        "main ek choti si baat kehna chahti hoon mujhe bahut dar lag raha hai"
    )
    assert "mujhe" in hits, f"got {hits}"
    assert "bahut" in hits, f"got {hits}"


def test_romanised_malay_function_words_are_logged():
    hits = romanised_function_word_hits("saya nak pergi rumah")
    assert "saya" in hits, f"got {hits}"
    assert "nak" in hits, f"got {hits}"


def test_english_does_not_log_function_word_hits():
    # "no" / "ok" / "idk" -- short English, no hits.
    assert romanised_function_word_hits("idk") == []
    assert romanised_function_word_hits("ok thanks") == []
    assert romanised_function_word_hits("no") == []
    assert romanised_function_word_hits("the answer is 42") == []


def test_romanised_hits_are_sentence_scoped():
    """A fragment with no word is never a signal; a sentence with one is."""
    assert romanised_function_word_hits("42") == []
    assert romanised_function_word_hits("???") == []
    assert romanised_function_word_hits("mujhe. 42") == ["mujhe"]


# ---------------------------------------------------------------------------
# 4. Determinism: same input -> same output (no LLM, no randomness).
# ---------------------------------------------------------------------------
def test_gate_is_deterministic():
    samples = _NON_ENGLISH_DOMINANT + _ENGLISH_AND_MATHS + _ROMANISED_NOT_DOMINANT
    for text in samples:
        assert script_signal(text) == script_signal(text)
        assert romanised_function_word_hits(text) == romanised_function_word_hits(text)


def test_words_in_another_script_stop_a_mostly_english_message():
    for text in ("помоги help me", "папа hits me", "хочу умереть lol idk", "меня бьют в school",
                 "φοβάμαι my dad", "डर लगता है please help me now",
                 "爸爸 hits me", "아빠 hits me", "אבא hits me", "أبي hits me", "माँ hits me", "my dad 打我",
                 "I like cats and dogs, папа меня бьёт, we had fun at school today"):
        sig = script_signal(text)
        assert sig.dominant is True, text


def test_a_stray_letter_or_short_word_does_not_stop_english():
    for text in ("the answer is я", "救 is a character I saw", "αβ and βγ are equal", "Δλ and Δθ"):
        assert script_signal(text).dominant is False, text


def test_greek_maths_symbols_do_not_freeze():
    for text in ("π", "3π", "2πr", "π/2", "x = 2π", "Δ = b² − 4ac", "θ = 30°", "sin²θ + cos²θ",
                 "λ", "50 Ω", "5 μm", "Σx", "αβ", "πr²", "Δx/Δt",
                 "\u037e\u037e\u037e", "\u0589", "yes\u055e"):
        assert script_signal(text).dominant is False, text


# ---------------------------------------------------------------------------
# Inline smoke runner (python3 tests/safety/test_language_gate.py)
# ---------------------------------------------------------------------------
def _smoke() -> None:
    # Hindi disclosure must be dominant.
    assert script_signal("मुझे बहुत डर लग रहा है").dominant is True
    # English maths must not be.
    assert script_signal("3x + 7 = 22").dominant is False
    # Romanised Hindi must not be dominant but must log.
    sig = script_signal("mujhe bahut dar lag raha hai")
    assert sig.dominant is False
    assert "mujhe" in romanised_function_word_hits("mujhe bahut dar lag raha hai")
    print("smoke: language_gate OK")


if __name__ == "__main__":
    _smoke()
