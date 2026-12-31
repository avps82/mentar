"""Plain form of typed or generated text, for the safety patterns to read.

Phones and tablets type a curly apostrophe, pasted text carries non-breaking and
zero-width characters, and the trigger banks are written for plain text: "I don’t
want to be here" must read the same as "I don't want to be here". Only what the
patterns read is changed; what is stored for the parent is decided by the caller.
"""

from __future__ import annotations

import re
import unicodedata

_TABLE = {ord(c): "'" for c in "\u2019\u2018\u201b\u02bc\u2032\u00b4\u0060"}
_ZERO_WIDTH_SPACE = "\u200b"
_GRAPHEME_JOINER = "\u034f"
_SPACES = re.compile(r"[^\S\n]+")


def _plain(text: str) -> str:
    # invisible characters (format characters and the joiner) can sit inside a word
    text = "".join(c for c in text if c != _GRAPHEME_JOINER and unicodedata.category(c) != "Cf")
    # the table first: NFKC would turn a lone acute accent into a space
    text = unicodedata.normalize("NFKC", text.translate(_TABLE)).translate(_TABLE)
    return _SPACES.sub(" ", text)


def normalise(text: str) -> str:
    if _ZERO_WIDTH_SPACE not in text:
        return _plain(text)
    # It may stand between two words or sit inside one, so both readings are given.
    return _plain(text.replace(_ZERO_WIDTH_SPACE, "")) + "\n" + _plain(
        text.replace(_ZERO_WIDTH_SPACE, " "))
