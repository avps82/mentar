"""Builds one testlet. Numeracy is drawn from the practice generators; reading from the
authored passage bank.

Difficulty is approximated by the YEAR LEVEL a numeracy skill comes from (nothing here is
calibrated): easier testlets borrow from two years below; harder ones add this year's
STRETCH_NODES (content not usually taught by the March test). Each testlet keeps a fixed
spread across the strands, and no skill is asked more than twice in one testlet while
another skill is still free.
"""

from __future__ import annotations

import collections
import random
from functools import cache
from typing import Any

import yaml

from mentar.engine.au_items import AU_YEAR2_GENERATORS
from mentar.engine.itemgen import GenFn, ItemGenerator
from mentar.engine.naplan_items import (
    EXAM_EXCLUDED_NODES,
    HARDEST_ONLY_NODES,
    NAPLAN_ITEM_SOURCES,
    STRETCH_NODES,
    misspelling,
    spelling_sentence,
    spelling_words,
)
from mentar.engine.naplan_reading import load_passages
from mentar.naplan import constants as C
from mentar.naplan.items import ExamItem
from mentar.naplan.special import order_item, word_item, writing_item
from mentar.paths import bundle_root

# Skills a child can reasonably do without a calculator (Years 7 and 9, first part).
NONCALC_NODES = {
    7: ("nap7n_integers", "nap7n_order_ops", "nap7n_fractions", "nap7n_mult_decimals",
        "nap7n_equations", "nap7n_angles", "nap7n_quadrant", "nap7n_area_rectangle", "nap7n_equations_times"),
    9: ("nap9n_expressions", "nap9n_combine", "nap9n_two_step", "nap9n_index_laws",
        "nap9n_neg_mult", "nap9n_squares", "nap9n_index_numeric"),
}

_STRAND_GROUP = {"Number": "number", "Algebra": "number", "Finance": "number", "Measurement": "measurement",
                 "Space": "space", "Statistics": "statistics", "Probability": "statistics"}
_SHARES = (("number", 0.50), ("measurement", 0.20), ("space", 0.15), ("statistics", 0.15))
# testlet code -> share of questions from (two years below, this year, this year's stretch).
# Nothing comes from above the year: NAPLAN's hard questions stay within the year tested.
_LEVEL_MIX = {"C": (0.7, 0.3, 0.0), "B": (0.4, 0.6, 0.0), "A": (0.0, 1.0, 0.0), "A0": (0.0, 1.0, 0.0),
              "E": (0.0, 0.85, 0.15), "D": (0.0, 0.65, 0.35), "F": (0.0, 0.4, 0.6)}
# Year 2 skills that are not Number (Year 3's easier testlets borrow these)
_Y2_STRAND = {"au2_length_compare": "Measurement", "au2_time_oclock": "Measurement",
              "au2_position_words": "Space"}
_MAX_PER_SKILL = 2
# reading passage difficulty preferred for each testlet code, best first
_PASSAGE_PREF = {"C": "CBAEDF", "B": "BCAEDF", "A": "ABECDF", "E": "EADBFC", "D": "DEFABC", "F": "FDEABC"}


@cache
def numeracy_skills(year: int) -> tuple[tuple[str, str, str], ...]:
    """(node id, label, strand) for one year's NAPLAN numeracy pack."""
    path = bundle_root() / "curriculum" / "templates" / "AU_NAPLAN" / f"year{year}_numeracy.md"
    front = yaml.safe_load(path.read_text(encoding="utf-8").split("\n---\n")[0])
    return tuple((c["id"], c["label"], c["strand"]) for c in front["concepts"])


def _pool(year: int) -> list[tuple[str, str, str, GenFn]]:
    """(node, label, strand, generator) for a source year; empty if there is none."""
    if year == 1:  # Year 3's easier testlets borrow Year 2 skills, each under its own strand
        return [(n, "Year 2 skills", _Y2_STRAND.get(n, "Number"), fn) for n, fn in AU_YEAR2_GENERATORS.items()]
    if year not in C.YEARS:
        return []
    gens = NAPLAN_ITEM_SOURCES[f"naplan_y{year}_numeracy"]
    return [(n, label, strand, gens[n]) for n, label, strand in numeracy_skills(year)]


def _quotas(size: int) -> dict[str, int]:
    quotas = {group: max(1, round(size * share)) for group, share in _SHARES}
    quotas["number"] += size - sum(quotas.values())
    return quotas


def _draw(node: str, label: str, strand: str, fn, rng: random.Random, seen: set[str],
          uid: str) -> ExamItem | None:
    gen = ItemGenerator({node: fn}, rng=rng)
    for _ in range(12):
        item = gen._make(node)
        if item is None:  # no generator for this node
            break
        stem = item.stem or item.problem
        key = stem if not item.visual else stem + "\n".join(item.visual)
        if item.answer_type == "mc4" and item.choices:
            # "Which of these is a pronoun?" with other words is another question: the
            # right answer is part of what was asked.
            key += "\n" + item.choices["ABCD".index(item.answer)]
        if key not in seen:
            seen.add(key)
            mc = item.answer_type == "mc4"
            # the format hint is dropped below, so say what form a fraction answer takes
            if item.answer_type == "fraction" and "/" in item.answer and "fraction" not in stem.lower():
                stem += " Give your answer as a fraction or mixed number."
            return ExamItem(
                uid=uid, kind="mc" if mc else "text", stem=stem, answer=item.answer,
                answer_type=item.answer_type, checker=item.checker, group=strand, node=node,
                choices=item.choices if mc else None, visual=item.visual,
                # no format_hint: for most NAPLAN skills it states the method (the area formula...)
            )
    return None


def numeracy_testlet(year: int, code: str, size: int, rng: random.Random, seen: set[str],
                     prefix: str) -> list[ExamItem]:
    lower_year = 1 if year == 3 else year - 2
    mix = _LEVEL_MIX[code]
    own = [r for r in _pool(year)
           if r[0] not in EXAM_EXCLUDED_NODES and (code == "F" or r[0] not in HARDEST_ONLY_NODES)]
    levels = {"lower": _pool(lower_year), "own": [r for r in own if r[0] not in STRETCH_NODES],
              "stretch": [r for r in own if r[0] in STRETCH_NODES]}
    if code == "A0":
        levels["own"] = [r for r in levels["own"] if r[0] in NONCALC_NODES[year]]
    # which level each slot comes from, in the mix's proportions
    n_lower = round(size * mix[0]) if levels["lower"] else 0
    n_stretch = round(size * mix[2])
    slots = ["lower"] * n_lower + ["stretch"] * n_stretch + ["own"] * (size - n_lower - n_stretch)
    rng.shuffle(slots)
    groups = [g for g, n in _quotas(size).items() for _ in range(n)]
    rng.shuffle(groups)

    out: list[ExamItem] = []
    uses: collections.Counter[str] = collections.Counter()
    for i, (level, group) in enumerate(zip(slots, groups, strict=True)):
        # this level and strand, else (for a stretch slot) any stretch skill, else this
        # year's strand, else anything at this year. A list whose skills have all been asked
        # _MAX_PER_SKILL times is passed over: Year 9's one Number-strand stretch skill once
        # took 7 of a hard set's 16 questions.
        candidates = ([r for r in levels[level] if _STRAND_GROUP[r[2]] == group],
                      levels["stretch"] if level == "stretch" else [],
                      [r for r in levels["own"] if _STRAND_GROUP[r[2]] == group],
                      levels["own"])
        for c in candidates:
            if rows := [r for r in c if uses[r[0]] < _MAX_PER_SKILL]:
                break
        else:  # every skill is at the limit: repeat one
            rows = next(c for c in candidates if c)
        fresh = [r for r in rows if not uses[r[0]]] or rows
        node, label, strand, fn = rng.choice(fresh)
        item = _draw(node, label, strand, fn, rng, seen, f"{prefix}-{i}")
        if item is None:  # that skill has run out of new questions: any other one
            spare = rng.sample(levels["own"], len(levels["own"]))
            for node, label, strand, fn in sorted(spare, key=lambda r: uses[r[0]]):
                item = _draw(node, label, strand, fn, rng, seen, f"{prefix}-{i}")
                if item:
                    break
        if item is None:
            raise RuntimeError(f"cannot build a Year {year} numeracy testlet {code}: out of new questions")
        uses[item.node] += 1
        out.append(item)
    return out


def reading_testlet(year: int, code: str, rng: random.Random, seen: set[str], prefix: str) -> list[ExamItem]:
    """Three unseen passages nearest the testlet's difficulty, each with all its questions in order."""
    pref = _PASSAGE_PREF[code]
    unused = [p for p in load_passages(year) if p["id"] not in seen]
    rng.shuffle(unused)
    unused.sort(key=lambda p: pref.index(p["difficulty"]))
    chosen = unused[: C.PASSAGES_PER_TESTLET]
    if len(chosen) < C.PASSAGES_PER_TESTLET:
        raise RuntimeError(f"the Year {year} passage bank is too small for another testlet")
    out: list[ExamItem] = []
    base, extra = divmod(C.READING_ITEMS[year], len(chosen))
    for n, p in enumerate(chosen):
        seen.add(p["id"])
        questions = p["questions"]
        take = min(base + (n < extra), len(questions))
        for q in [questions[i] for i in sorted(rng.sample(range(len(questions)), take))]:
            right = q["choices"][ord(q["answer"]) - 65]
            choices = list(q["choices"])
            rng.shuffle(choices)
            out.append(ExamItem(
                uid=f"{prefix}-{len(out)}", kind="mc", stem=q["stem"].strip(),
                answer="ABCD"[choices.index(right)], answer_type="mc4", checker="mc_choice",
                group=q["skill"], node=f"nap{year}r_{q['skill']}", choices=tuple(choices),
                passage_title=p["title"], passage=p["body"].strip(),
            ))
    return out


# share of a spelling set taken from the harder words, by testlet code
_HARD_WORDS = {"C": 0.0, "B": 0.2, "A": 0.4, "E": 0.6, "D": 0.8, "F": 1.0}


# Words the test pages themselves print ("Year 3" in the title, "45 minutes" on the start
# page, "Your answer"): a child could copy them, so they are never asked in a test.
_ON_THE_PAGE = frozenset({"answer", "minute", "year"})


def _shown(year: int, word: str) -> str:
    """What a proofreading question puts on the page besides the word itself."""
    return spelling_sentence(year, word).replace("{w}", " ").casefold()


def spelling_testlet(year: int, code: str, stage: int, rng: random.Random, seen: set[str],
                     prefix: str) -> list[ExamItem]:
    """Sets one and two are heard and typed; set three is proofreading, as in the real test.

    Every answer of the part can still be changed while set three is open, so no
    proofreading sentence may show any word of the part spelt out (not even inside a
    longer one: "everyone" gives away "every").
    """
    size = C.SPELLING_ITEMS[year]
    easy, hard = spelling_words(year)
    used = {k[2:].casefold() for k in seen if k.startswith("w:")}
    proofread = stage >= C.STAGES
    words: list[str] = []

    def fits(word: str) -> bool:
        if f"w:{word}" in seen or word in words or word in _ON_THE_PAGE:
            return False
        if not proofread:
            return True
        w = word.casefold()
        return (not any(other in _shown(year, word) for other in used | {x.casefold() for x in words})
                and not any(w in _shown(year, x) for x in words))

    def take(pool: list[str], count: int) -> None:
        for word in rng.sample(pool, len(pool)):
            if len(words) >= count:
                return
            if fits(word):
                words.append(word)

    take(hard, round(size * _HARD_WORDS[code]))
    take(easy, size)
    take(hard, size)
    if len(words) < size:
        raise RuntimeError(f"cannot build a Year {year} spelling testlet {code}: out of words")
    rng.shuffle(words)
    out = []
    for i, word in enumerate(words):
        seen.add(f"w:{word}")
        sentence = spelling_sentence(year, word)
        base: dict[str, Any] = dict(uid=f"{prefix}-{i}", answer=word, answer_type="word", checker="word",
                    group="spelling", node=f"nap{year}c_spelling")
        if stage < C.STAGES:
            out.append(ExamItem(kind="dictation", stem="Spell the word you hear.",
                                say=f"{word}. {sentence.format(w=word)} {word}.", **base))
        else:
            wrong = sentence.format(w=misspelling(year, word))
            stem = f"One word is spelt incorrectly. Type it correctly.\n\n“{wrong}”"
            out.append(ExamItem(kind="proofread", stem=stem, **base))
    return out


def grammar_testlet(year: int, code: str, rng: random.Random, seen: set[str], prefix: str) -> list[ExamItem]:
    """Grammar and punctuation from the practice skills; easier sets borrow from two years below."""
    def pool(y: int) -> list[tuple[str, object]]:
        source = NAPLAN_ITEM_SOURCES.get(f"naplan_y{y}_conventions", {})
        return [(n, fn) for n, fn in source.items() if not n.endswith(("_spelling", "_proofread", "_spelltype"))]

    size = C.GRAMMAR_ITEMS[year]
    lower, own = pool(year - 2), pool(year)
    n_lower = round(size * _LEVEL_MIX[code][0]) if lower else 0
    picks = []
    for rows, count in ((lower, n_lower), (own, size - n_lower)):
        bag: list = []
        while len(bag) < count:  # every skill once before any repeats
            bag += rng.sample(rows, len(rows))
        picks += bag[:count]
    rng.shuffle(picks)
    out = []
    for i, (node, fn) in enumerate(picks):
        item = None
        for candidate, gen in [(node, fn), *rng.sample(own, len(own))]:
            item = _draw(candidate, candidate, "grammar and punctuation", gen, rng, seen, f"{prefix}-{i}")
            if item:
                break
        if item is None:
            raise RuntimeError(f"cannot build a Year {year} grammar testlet {code}: out of new questions")
        out.append(item)
    return out


def build_testlet(kind: str, year: int, code: str, rng: random.Random, seen: set[str],
                  prefix: str, stage: int = 1) -> list[ExamItem]:
    if kind == "reading":
        return reading_testlet(year, code, rng, seen, prefix)
    if kind == "spelling":
        return spelling_testlet(year, code, stage, rng, seen, prefix)
    if kind == "writing":
        return [writing_item(year, rng, f"{prefix}-0")]
    if kind == "grammar":
        items = grammar_testlet(year, code, rng, seen, prefix)
        picked = word_item(year, rng, seen, items[-1].uid)  # one click-a-word question per set
        return [*items[:-1], picked] if picked else items
    size = C.NONCALC_ITEMS if kind == "noncalc" else C.NUMERACY_ITEMS[year]
    items = numeracy_testlet(year, code, size, rng, seen, prefix)
    # one put-in-order question per set, in place of the last plain Number question
    at = max((i for i, item in enumerate(items) if item.group == "Number"), default=None)
    if at is not None:
        items[at] = order_item(year, rng, items[at].uid)
    return items
