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

import yaml

from mentar.engine.au_items import AU_YEAR2_GENERATORS
from mentar.engine.itemgen import ItemGenerator
from mentar.engine.naplan_items import (
    EXAM_EXCLUDED_NODES,
    HARDEST_ONLY_NODES,
    NAPLAN_ITEM_SOURCES,
    STRETCH_NODES,
)
from mentar.engine.naplan_reading import load_passages
from mentar.naplan import constants as C
from mentar.naplan.items import ExamItem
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


def _pool(year: int) -> list[tuple[str, str, str, object]]:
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
        stem = item.stem or item.problem
        key = stem if not item.visual else stem + "\n".join(item.visual)
        if key not in seen:
            seen.add(key)
            mc = item.answer_type == "mc4"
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
    """Two unseen passages nearest the testlet's difficulty, each with all its questions in order."""
    pref = _PASSAGE_PREF[code]
    unused = [p for p in load_passages(year) if p["id"] not in seen]
    rng.shuffle(unused)
    unused.sort(key=lambda p: pref.index(p["difficulty"]))
    chosen = unused[: C.PASSAGES_PER_TESTLET]
    if len(chosen) < C.PASSAGES_PER_TESTLET:
        raise RuntimeError(f"the Year {year} passage bank is too small for another testlet")
    out: list[ExamItem] = []
    for p in chosen:
        seen.add(p["id"])
        for q in p["questions"]:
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


def build_testlet(kind: str, year: int, code: str, rng: random.Random, seen: set[str],
                  prefix: str) -> list[ExamItem]:
    if kind == "reading":
        return reading_testlet(year, code, rng, seen, prefix)
    size = C.NONCALC_ITEMS if kind == "noncalc" else C.NUMERACY_ITEMS[year]
    return numeracy_testlet(year, code, size, rng, seen, prefix)
