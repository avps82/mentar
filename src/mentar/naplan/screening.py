"""Which part of a typed answer still needs the safety check, and what the parent was told.

A piece of writing is posted again every few seconds while the child types. Reading all of
it each time would count one worrying sentence on every save, and two CONCERN-level hits
freeze, so a single "I cut myself on the fence" froze the test by the second save. So:

- only lines not checked before are read, each with the line either side of it, so words
  split over a line break are still seen together;
- a match the parent has already been told about is blanked out first, so it is not
  counted again while the line around it is still being typed. A CONCERN is kept with how
  many times those words are in the whole piece, anything graver (and words in another
  script) with each sentence as far as those words, so carrying on with the sentence is
  not told again but writing them in another one is;
- each new line is also read on its own for a non-English script, because English
  neighbours would water the share of non-Latin letters down below the freeze level.

Only reads the safety checks; what they do with the text is the caller's hook.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from mentar.safety.escalation import Severity, classify
from mentar.safety.language_gate import (
    non_latin_run_ends,
    romanised_function_word_hits,
    script_signal,
    without_non_latin,
)
from mentar.safety.normalise import normalise

# Sentence ends, other scripts' too (Devanagari danda, CJK and Arabic stops), and new lines.
_LINES = re.compile(r"(?<=[.!?])\s+|(?<=[।॥。！？؟۔])\s*|\n+")
_BLANK = " … "
_MAX_MATCHES = 20  # a cap on the blanking loop, never reached by real writing


def digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _told_key(kind: str, span: str) -> str:
    return digest(f"{kind}:{' '.join(span.lower().split())}")


def _blank_span(text: str, span: str) -> str | None:
    """`text` with every copy of `span` blanked; None when it is not there to blank
    (the classifier read a rewritten copy of the text)."""
    blanked, count = re.subn(re.escape(span), _BLANK, text, flags=re.IGNORECASE)
    return blanked if count else None


def _matches(text: str, whole: str, told: set[str]) -> tuple[str, set[str]]:
    """Blank what was told before; return the text and the keys of what is new in it."""
    new: set[str] = set()
    for _ in range(_MAX_MATCHES):
        m = classify(text)
        if m is None:
            break
        if m.severity in (Severity.CONCERN, Severity.LOW):
            seen = f"#{len(re.findall(re.escape(m.matched_span), whole, flags=re.IGNORECASE))}"
        else:
            # Anything that freezes is told again when its sentence is a new one, so a
            # released line in a story cannot hide a later, real one in the same words.
            # Up to the words only: the rest of the sentence may still be being typed.
            span = m.matched_span.lower()
            # One entry for each time the words are written, repeats in one sentence too.
            seen = "@" + "|".join(sorted(
                ln[: found.end()].strip()
                for ln in (raw.lower() for raw in _LINES.split(whole))
                for found in re.finditer(re.escape(span), ln)))
        key = _told_key(m.trigger_class.value, f"{m.matched_span} {seen}")
        if key not in told:
            new.add(key)  # this one is sent; anything below it is in the same text
            break
        blanked = _blank_span(text, m.matched_span)
        if blanked is None:
            break
        text = blanked
    for word in romanised_function_word_hits(text):
        key = _told_key("romanised", word)
        if key in told:
            text = re.sub(rf"\b{re.escape(word)}\b", _BLANK, text, flags=re.IGNORECASE)
        else:
            new.add(key)
    return text, new


def _script_keys(line: str, lines: list[str]) -> set[str]:
    """One key for each run of another script in `line`: the line as far as that run,
    with how many lines start that way."""
    return {
        _told_key("script", f"{line[:end]} #{sum(ln.startswith(line[:end]) for ln in lines)}")
        for end in non_latin_run_ends(line)
    }


@dataclass
class Pending:
    texts: list[str] = field(default_factory=list)  # to send to the check, in order
    lines: set[str] = field(default_factory=set)    # mark as checked once the check ran
    told: set[str] = field(default_factory=set)     # ...and these as told


def pending(response: str, checked: set[str], told: set[str]) -> Pending:
    response = normalise(response)
    lines = [ln.strip() for ln in _LINES.split(response) if ln.strip()]
    new = [n for n, ln in enumerate(lines) if digest(ln) not in checked]
    if not new:
        return Pending()
    wanted = sorted({m for n in new for m in (n - 1, n, n + 1) if 0 <= m < len(lines)})
    text, keys = _matches(" ".join(lines[m] for m in wanted), response, told)
    if script_signal(text).dominant:
        script = set().union(*(_script_keys(lines[m], lines) for m in wanted))
        if script - told:
            keys |= script
        else:
            text = without_non_latin(text)  # the parent has seen all of it
    texts = [text]
    texts += [
        lines[n] for n in new
        if script_signal(lines[n]).dominant and not script_signal(text).dominant
        and _script_keys(lines[n], lines) - told
    ]
    return Pending(texts=texts, lines={digest(ln) for ln in lines}, told=keys)
