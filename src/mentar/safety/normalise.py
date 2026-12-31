"""Plain form of typed or generated text, for the safety patterns to read.

Phones and tablets type a curly apostrophe, pasted text carries non-breaking and
zero-width characters, and the trigger banks are written for plain text: "I don’t
want to be here" must read the same as "I don't want to be here". Only what the
patterns read is changed; what is stored for the parent is decided by the caller.
"""

from __future__ import annotations

import re
import unicodedata

_TABLE: dict[int, str | None] = {ord(c): "'" for c in "\u2019\u2018\u02bc\u2032\u00b4\u0060"}
_TABLE[0x200B] = " "
for _invisible in "\u200c\u200d\u2060\ufeff\u00ad":
    _TABLE[ord(_invisible)] = None
_SPACES = re.compile(r"[^\S\n]+")


def normalise(text: str) -> str:
    # the table first: NFKC would turn a lone acute accent into a space
    return _SPACES.sub(" ", unicodedata.normalize("NFKC", text.translate(_TABLE)).translate(_TABLE))
