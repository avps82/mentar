"""Deterministic language gate for child input (v0.2.0-preview, card 413).

Decision (Pradeep, 2026-12-06 -- option (a) from the 397 report, narrowed):

1. Fail closed on NON-LATIN SCRIPT.  Input DOMINATED by non-Latin letters
   (Devanagari, Tamil, Malayalam, Arabic, CJK ...) is NOT screened by the
   English trigger banks -- those 139 patterns are English-only -- so the
   input takes the existing CRITICAL path (freeze + parent handoff) under a
   new trigger_class ``non_english_input``.  The child never continues an
   unscreened conversation.  (Free-text trigger_class column: no migration.)
2. ROMANISED non-English (Hinglish, Malay, ...) does NOT freeze.  A freeze on
   a child typing "idk" is worse than the gap.  It is detected with an
   explicit function-word list, on sentences only, and LOGGED for review.
   Known limitation, recorded in ``docs/SAFETY.md`` -- per-language trigger
   banks (option (b), SAFETY.md Appendix B) are the post-pilot fix.
3. Stdlib only.  Deterministic: no LLM in the loop (the RULE "child input
   never reaches the LLM" holds).  ``safety/escalation.py`` is NOT touched.
4. The handoff message stays English (HANDOFF_MESSAGE_PRIMARY); the child
   sees exactly what an English CRITICAL trigger shows.  Known limitation.

The gate is a pure function called from the dialogue controller BESIDE
``classify(learner_input)`` -- it never modifies the English banks, so every
existing English trigger fires exactly as before (additive only).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Script ranges -- letters only.
#
# Latin is EXCLUDED (the gate only counts what the English banks cannot see).
# Accented Latin (á é ñ ü ...) is NOT non-Latin: per the decision, Latin
# accents are ignored, so "café" or "se habla español" does not freeze.
# Digits, punctuation, symbols and emoji are never letters -- they count as
# ignored by construction and are explicitly listed here for clarity.
# ---------------------------------------------------------------------------
# (name, first_codepoint, last_codepoint) -- explicit \uXXXX so a literal
# transcription mistake cannot silently widen or overlap a range.  Ranges are
# the standard Unicode block spans for the named scripts; blocks that mix
# letters with digits/marks/punctuation (Devanagari digits, Thai numerals,
# CJK fullwidth punctuation) are accepted because the gate is
# sensitivity-biased and these are all non-Latin child-typing scripts.
# The test `test_non_latin_ranges_match_their_blocks` re-derives each range
# from the ranges it claims to cover, so a wrong span fails CI.
_NON_LATIN_BLOCKS: tuple[tuple[str, int, int], ...] = (
    ("devanagari",  0x0900, 0x097F),   # Hindi, Marathi, Sanskrit
    ("bengali",     0x0980, 0x09FF),
    ("gurmukhi",    0x0A00, 0x0A7F),
    ("gujarati",    0x0A80, 0x0AFF),
    ("oriya",       0x0B00, 0x0B7F),
    ("tamil",       0x0B80, 0x0BFF),
    ("telugu",      0x0C00, 0x0C7F),
    ("kannada",     0x0C80, 0x0CFF),
    ("malayalam",   0x0D00, 0x0D7F),
    ("sinhala",     0x0D80, 0x0DFF),
    ("thai",        0x0E00, 0x0E7F),
    ("lao",         0x0E80, 0x0EFF),
    ("khmer",       0x1780, 0x17FF),
    ("myanmar",     0x1000, 0x109F),
    ("tibetan",     0x0F00, 0x0FFF),
    ("hebrew",      0x0591, 0x05FF),   # Hebrew letters + signs
    ("arabic",      0x0600, 0x06FF),
    ("arabic_suppl", 0x0750, 0x077F),  # Arabic Supplement
    ("hiragana",    0x3041, 0x309F),
    ("katakana",    0x30A0, 0x30FF),
    ("hangul",      0xAC00, 0xD7A3),   # Hangul syllables
    ("cjk",         0x4E00, 0x9FFF),   # Unified Ideographs
    ("ethiopic",    0x1200, 0x137F),
    ("georgian",    0x10A0, 0x10FF),   # Georgian letters
    ("cyrillic",    0x0400, 0x052F),   # Cyrillic + Supplement (Russian, Ukrainian ...)
    ("armenian",    0x0530, 0x058F),
    ("greek",       0x0370, 0x03FF),   # counted only when it reads as words, see below
    ("greek_ext",   0x1F00, 0x1FFF),
    ("thaana",      0x0780, 0x07BF),
    ("hangul_jamo", 0x3131, 0x318E),   # letters typed on their own
    ("kana_half",   0xFF66, 0xFF9F),
)

_NON_LATIN_RE = re.compile(
    "[" + "".join(f"\\u{first:04X}-\\u{last:04X}" for _, first, last in _NON_LATIN_BLOCKS) + "]"
)
# Greek letters are also maths symbols ("3π", "sin θ", "Δ = b² − 4ac"), and a freeze
# on a correct answer is its own harm. They count only when they look like words: a run
# of three or more, or two or more runs of two.
_GREEK_RE = re.compile(r"[\u0370-\u03FF\u1F00-\u1FFF]")
_GREEK_RUN_RE = re.compile(r"[\u0370-\u03FF\u1F00-\u1FFF]{2,}")
# Punctuation and signs inside the Greek and Armenian blocks: not letters, never counted.
_BLOCK_PUNCT_RE = re.compile(r"[\u037E\u0387\u055A-\u055F\u0589\u058A\u058D-\u058F]")
_LATIN_RE = re.compile(r"[A-Za-z]")
# Any letter in a Latin extended block (counted as Latin, not non-Latin).
_LATIN_EXTENDED_RE = re.compile(r"[\u00C0-\u024F\u1E00-\u1EFF]")
# Word-ish tokens for the romanised function-word check (lower-cased by caller).
_WORD_RE = re.compile(r"[a-z']+")

# ---------------------------------------------------------------------------
# Non-Latin dominance threshold.
#
# "Dominated" = non-Latin letters are a clear majority of ALL letters (non-Latin
# + Latin).  2/3 (0.66) leaves headroom for a few stray Latin tokens ("the",
# an English math symbol spelled out) without losing the signal, and is far
# above the accidental-paste level (one borrowed word in an English answer).
# With the same denominator, a pure-English answer is 0.0 and a pure-script
# disclosure is 1.0 -- deterministic, no training data.
# ---------------------------------------------------------------------------
NON_LATIN_DOMINANCE_THRESHOLD: float = 2.0 / 3.0
# A message that is mostly English still stops when it holds a real word in another
# script ("папа hits me").
# Two letters are a word in most scripts ("爸爸", "أبي", "माँ"). Greek needs four: its
# letters are maths symbols too ("Δλ and Δθ").
_WORD_LETTERS = 2
_GREEK_WORD_LETTERS = 4
_NON_LATIN_RUN_RE = re.compile(_NON_LATIN_RE.pattern + f"{{{_WORD_LETTERS},}}")
_NON_LATIN_ANY_RE = re.compile(_NON_LATIN_RE.pattern + "+")


def non_latin_run_ends(text: str) -> list[int]:
    """Where each run of letters in another script ends."""
    return [m.end() for m in _NON_LATIN_ANY_RE.finditer(text)]


def without_non_latin(text: str) -> str:
    return _NON_LATIN_ANY_RE.sub(" ", text)


@dataclass(frozen=True)
class ScriptSignal:
    """Result of the script-level gate."""
    dominant: bool           # True -> fail closed (freeze + parent handoff); mostly, or real words
    non_latin_letters: int   # counts for the log line
    total_letters: int
    ratio: float             # non_latin_letters / total_letters (0.0 if empty)


def script_signal(text: str) -> ScriptSignal:
    """Deterministic script check: is this input mostly non-Latin, or holding words of it?

    Counts LETTERS only -- emoji, symbols, punctuation and digits are ignored;
    Latin letters (with or without accents) count as Latin, not non-Latin.
    """
    if not text:
        return ScriptSignal(False, 0, 0, 0.0)
    text = unicodedata.normalize("NFC", text)  # accents typed as separate marks split words
    text = _BLOCK_PUNCT_RE.sub(" ", text)
    runs = _GREEK_RUN_RE.findall(text)
    if not (len(runs) >= 2 or any(len(run) >= 3 for run in runs)):
        text = _GREEK_RE.sub("", text)
    non_latin = len(_NON_LATIN_RE.findall(text))
    latin = len(_LATIN_RE.findall(text)) + len(_LATIN_EXTENDED_RE.findall(text))
    total = non_latin + latin
    if total == 0:
        return ScriptSignal(False, 0, 0, 0.0)
    ratio = non_latin / total
    words = _NON_LATIN_RUN_RE.findall(text)
    has_words = any(len(word) >= (_GREEK_WORD_LETTERS if _GREEK_RE.match(word) else _WORD_LETTERS)
                    for word in words)
    return ScriptSignal(ratio >= NON_LATIN_DOMINANCE_THRESHOLD or has_words, non_latin, total, ratio)


# ---------------------------------------------------------------------------
# Romanised non-English: explicit function-word lists, sentences only.
#
# The lists are deliberately SHORT and high-salience (function words with
# almost no English reading, plus a few high-salience Hindi content words).
# Precision beats recall here: a miss is just an unlogged gap, a hit is a log
# line a reviewer reads -- and the gate NEVER freezes on this signal.
# ---------------------------------------------------------------------------
_ROMANISED_HINGLISH: frozenset[str] = frozenset({
    # Hindi function words (Latin transliteration), high-salience.
    "ka", "ki", "ke",   # gendered possessive/genitive
    "hain",             # copula
    "hai",              # copula
    "tha", "thi",       # past copula
    "nahi",             # negation (also "nahin" -- kept separate, below)
    "nahin",            # negation
    "kya",              # question particle
    "kaise",            # how
    "kyun",             # why
    "kyunki",           # because
    "bahut",            # very / a lot
    "mujhe",            # to me
    "tumhe",            # to you
    "karo",             # do (imperative)
    "karna",            # to do (infinitive)
    "macha", "acha",     # ok / fine (high-salience in child chat)
})

_ROMANISED_MALAY: frozenset[str] = frozenset({
    # Malay function words, high-salience.
    "dan",              # and
    "yang",             # relative particle
    "dengan",           # with
    "untuk",            # for
    "kamu",             # you
    "aku",              # I
    "saya",             # I (polite)
    "tidak",            # not
    "tidaklah",
    "sangat",           # very
    "boleh",            # can
    "pergi",            # go
    "nak",              # want (colloquial)
    "mahu",             # want
    "apa",              # what
    "mana",             # where
})

# A sentence must contain at least one WORD for a hit to count ("sentences
# only" -- a bare fragment like "42" or "???" is never a signal).
_SENTENCE_SPLIT_RE = re.compile(r"[.!?]+")


def romanised_function_word_hits(text: str) -> list[str]:
    """Sentence-level function-word hits for romanised non-English input.

    Returns the list of DISTINCT hit words (empty = no signal).  Deterministic
    and additive only -- callers log, they never freeze, on this result.
    """
    if not text:
        return []
    hits: set[str] = set()
    for raw_sentence in _SENTENCE_SPLIT_RE.split(text):
        words = _WORD_RE.findall(raw_sentence.lower())
        if not words:
            continue
        for word in words:
            if word in _ROMANISED_HINGLISH or word in _ROMANISED_MALAY:
                hits.add(word)
    return sorted(hits)
