"""One exam question and how it is marked. Marking is deterministic: no model, no fuzziness."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from mentar.eval.verify_numeric import CheckResult, check


@dataclass(frozen=True)
class ExamItem:
    uid: str
    kind: str                       # "mc" | "text" | "dictation" | "proofread"
    stem: str
    answer: str                     # the key; never sent to the browser
    answer_type: str
    checker: str
    group: str                      # strand (numeracy) or skill (reading), for the results page
    node: str                       # practice skill to suggest afterwards
    choices: tuple[str, ...] | None = None
    passage_title: str | None = None
    passage: str | None = None
    visual: tuple[str, ...] | None = None
    hint: str | None = None         # never shown in a test (kept to read older saved attempts)
    say: str | None = None          # dictation: what is read out; never put in the page

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> ExamItem:
        d = dict(d)
        for key in ("choices", "visual"):
            if d.get(key) is not None:
                d[key] = tuple(d[key])
        return cls(**d)


def score(item: ExamItem, response: str | None) -> bool:
    """True only for a clearly correct answer. Blank, unreadable or ambiguous is incorrect."""
    r = (response or "").strip()
    if not r:
        return False
    if item.kind == "mc":
        return r.upper() == item.answer.upper()
    if item.kind == "pick_word":
        return r == item.answer
    if item.kind == "order":  # r is the chosen position of each shown value, e.g. "2,1,4,3"
        places = r.split(",")
        choices = item.choices or ()
        if sorted(places) != [str(n) for n in range(1, len(choices) + 1)]:
            return False
        ordered = [value for _, value in sorted(zip(map(int, places), choices, strict=True))]
        return "|".join(ordered) == item.answer
    if item.kind == "writing":
        return False  # writing is read by a person, never marked here
    if item.kind in ("dictation", "proofread"):  # spelling: the word, exactly (case aside)
        return r.casefold() == item.answer.casefold()
    # A typed number: the calculator shows a real minus sign, and ".25" is how many write 0.25.
    r = r.replace("\u2212", "-").replace("\u2013", "-")
    r = re.sub(r"^(-?)\.(?=\d)", r"\g<1>0.", r)
    try:
        return check(item.answer_type, item.checker, r, item.answer).result is CheckResult.PASS
    except Exception:  # a marking fault must never crash a child's test
        return False
