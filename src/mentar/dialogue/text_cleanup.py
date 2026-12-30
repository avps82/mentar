"""Deterministic text guards for LLM output (pure move from dialogue/controller.py, card 406).

Everything here POST-PROCESSES text the model has already produced: trims the
stump a token cap leaves, normalises the LaTeX tokens small models emit, and
scrubs an explanation at the line that would reveal the live answer. None of
it ever sees child-typed input — that text is routed/scored deterministically
before and after these helpers (AGENTS.md RULES).

Kept as module-level functions so the Help loop (dialogue/help_loop.py) and
the controller can share one implementation without an import cycle.
"""

from __future__ import annotations

import re

_SENTENCE_END = ".!?…:"
# A final line that is ONLY a list marker -- "2.", "A)", "iv.", "-", "*", "•" --
# is the start of an item the token cap swallowed, not content.
_STUMP_LINE_RE = re.compile(
    r"^\s*(?:\d{1,3}[.)]|[A-Za-z][.)]|[ivxIVX]{1,4}[.)]|[-*•])\s*$"
    # ...and a bare "Answer:" / "Final Answer:" heading with nothing after the
    # colon (2026-08-19 report: the model announced an answer it never wrote,
    # leaving the heading dangling above "Now you try it").
    r"|^\s*(?:final\s+)?answer\s*[:\-]?\s*$",
    re.IGNORECASE,
)


def _trim_truncated_tail(text: str) -> str:
    """Drop the stump an output-token cap leaves behind.

    Two stump shapes, applied repeatedly until the tail is clean (the second
    report's "…🏊\n\n2." needs both: the sentence-cut exposes the bare "2.",
    which the line rule then removes):

      * a MID-CLAUSE cut -- the text ends in a word character or comma/hyphen
        ("Because a") -> cut back to the last completed sentence;
      * a LIST-MARKER-ONLY final line ("2.", "A)", "-") -- the marker ends in
        "." so the sentence rule alone cannot see it -> drop the line.

    Clean endings (./!/?/:/quote/bracket/emoji) are left alone, so ordinary
    prose and card-style lines never change. If no earlier sentence boundary
    exists, the text is returned unchanged -- a stump is still better than
    nothing at all.
    """
    t = text.rstrip()
    for _ in range(6):                                   # bounded; each pass shrinks t
        lines = t.split("\n")
        if len(lines) > 1 and _STUMP_LINE_RE.match(lines[-1]):
            t = "\n".join(lines[:-1]).rstrip()
            continue
        if t and (t[-1].isalnum() or t[-1] in ",-"):
            cut = max(t.rfind(ch) for ch in _SENTENCE_END)
            if cut > 0:
                t = t[: cut + 1]
                continue
        break
    return t if t else text


# LaTeX the local models emit despite plain-text prompts. Narrow, additive list.
_LATEX_SUBS = [
    ("$\\rightarrow$", "→"), ("\\rightarrow", "→"),
    ("$\\times$", "×"), ("\\times", "×"),
    ("$\\div$", "÷"), ("\\div", "÷"),
    ("$\\cdot$", "·"), ("\\cdot", "·"),
]


# Paired inline-math delimiters: "$2 × 10 × 3 = 60$". Only strips the pair when
# the CONTENT carries a maths operator, so money survives: "$130 increases by
# 20%" has no closing pair, and "between $5 and $8" pairs around "5 and ",
# which has no operator (maintainer, 2026-08-20: the stray "$" read as a
# broken unit symbol next to "60 Joules").
_DOLLAR_MATH_RE = re.compile(r"\$([^$\n]{1,80}?)\$")


# Python power syntax, which models emit constantly for algebra ("x**2").
# ONLY when a digit follows, because markdown-lite renders bold with the same
# characters: "**important**" must survive, while "4x**2 + 3x**2 = 7x**2" must
# not be parsed as a bold span. It was -- a Year 12 explanation rendered
# "4x**2 + 3x**2" with "2 + 3x" in BOLD, mangling the maths (seen with a live
# model, 2026-08-29). Caret, not the prettier superscript, matching the same
# decision in app.py's _display_expr_text: the verifier ACCEPTS a caret and
# safe-rejects a superscript, so a child copying the display back is never
# marked wrong.
_POWER_STARS_RE = re.compile(r"\*\*(?=\d)")


def _normalise_llm_math(text: str) -> str:
    """Replace the LaTeX tokens models emit ("force $\\rightarrow$ a VECTOR")
    with the plain characters a child can read. Substring replacement on a
    fixed list -- never a LaTeX parser."""
    text = _POWER_STARS_RE.sub("^", text)
    for src, dst in _LATEX_SUBS:
        if src in text:
            text = text.replace(src, dst)
    def _unwrap(m):
        inner = m.group(1)
        if re.search(r"[=×÷+^/−]|\d\s*-\s*\d", inner):
            return inner
        # A bare ALGEBRAIC SYMBOL carries no operator, so the operator guard
        # left it wrapped and a Year 12 child read "The $y$ terms are like the
        # cars" (seen 2026-08-29 with a live model). Money is always $<digits>,
        # so a short letter-led token cannot be a price: "$y$", "$x2$", "$ab$"
        # unwrap; "$5 and $8" (digit-led) and "$130 increases" (unpaired) do not.
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_^]{0,3}", inner.strip()):
            return inner
        return m.group(0)
    return _DOLLAR_MATH_RE.sub(_unwrap, text)


# An explicit reveal formula: "Final Answer: A", "the answer is C", "Answer - 42".
_REVEAL_MC_RE = re.compile(
    r"\b(?:final\s+answer|the\s+answer\s+is|answer)\s*(?:[:\-–—]|\bis\b)\s*\(?([A-Da-d])\b(?![\w'])",
    re.IGNORECASE,
)


def _scrub_answer_reveal(text: str, answer_type: str, truth: str) -> str:
    """Cut an LLM Help explanation at the line that announces the final answer.

    The Help loop's contract is scaffold-then-recheck: the child attempts the
    question again after the explanation, so the explanation must not hand over
    the live answer (the deterministic card DOES -- but only via the explicit
    "Show me the working" press, which then hides itself). Everything before
    the reveal line is kept; if nothing substantial remains, "" is returned so
    the caller's existing retry/fallback path takes over.

    mc4 scrubs ANY explicit "answer: <letter>" formula -- a wrong letter handed
    over confidently is as bad as the right one. Other types scrub only a
    formula naming the LIVE ground truth, because bare numbers appear
    legitimately throughout worked arithmetic.
    """
    if not text:
        return text
    lines = text.splitlines()
    cut = None
    if answer_type == "mc4":
        for i, line in enumerate(lines):
            if _REVEAL_MC_RE.search(line):
                cut = i
                break
    elif answer_type == "word":
        # the word itself anywhere gives a spelling question away
        # ...and so does the word spelt out: "t-h-r-o-u-g-h", "T H R O U G H"
        needle = re.compile(
            r"(?<![^\W\d_])" + r"[\W_]{0,3}".join(map(re.escape, truth)) + r"(?![^\W\d_])",
            re.IGNORECASE,
        )
        cut = next((i for i, line in enumerate(lines) if truth and needle.search(line)), None)
    elif truth:
        needle = re.compile(
            r"\b(?:final\s+answer|the\s+answer\s+is|answer)\s*(?:[:\-–—]|\bis\b)\s*"
            + re.escape(truth) + r"(?![\w])",
            re.IGNORECASE,
        )
        for i, line in enumerate(lines):
            if needle.search(line):
                cut = i
                break
    if cut is None:
        return text
    kept = "\n".join(lines[:cut]).rstrip()
    return kept if len(kept) >= 40 else ""


# "Final Answer:" / "Answer:" as a heading (start of line) in HELP PROSE.
_EXAMPLE_ANSWER_HEADING_RE = re.compile(
    r"(?m)^[ \t]*(?:final\s+answer|answer)\s*[:：]", re.IGNORECASE
)


def _names_a_live_choice(text: str, item) -> bool:
    """True when *text* mentions the live mc4 item's CORRECT choice string.

    The correct choice only, deliberately (maintainer, 2026-08-20): naming a
    DISTRACTOR is legitimate teaching -- an explanation of connectives that may
    not say "between" while "between" sits among the options would collapse
    every English help into the canned fallback. Naming the CORRECT text
    ("methane is covalent" under "which is covalent?") is answering, whether
    the model saw the options or merely picked the canonical example.

    Word-boundary, case-insensitive; skipped when shorter than 3 characters or
    already present in the STEM (the stem is deliberately given to the model,
    so a word it contains cannot be treated as a leak).
    """
    if item is None or getattr(item, "answer_type", "") != "mc4":
        return False
    choices = getattr(item, "choices", None) or ()
    letter = str(getattr(item, "answer", "")).strip().upper()
    idx = "ABCD".find(letter)
    if idx < 0 or idx >= len(choices):
        return False
    c = str(choices[idx]).strip().lower()
    stem = (getattr(item, "stem", None) or "").lower()
    if len(c) < 3 or c in stem:
        return False
    return re.search(r"(?<![\w])" + re.escape(c) + r"(?![\w])", text.lower()) is not None


def _strip_trailing_questions(text: str) -> str:
    """Drop trailing question lines a model appends to a Help explanation.

    The FSM owns the single practice question; a tacked-on "… = ?" (often with a
    trailing emoji, so it doesn't even end in '?') makes it unclear which to
    answer. Remove trailing blank/question-bearing lines, keeping the prose +
    completed worked example.
    """
    lines = text.rstrip().split("\n")
    while lines and (not lines[-1].strip() or "?" in lines[-1]):
        lines.pop()
    return "\n".join(lines).rstrip()
