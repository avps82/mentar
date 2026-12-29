#!/usr/bin/env python3
"""Validate the NAPLAN-style reading passage bank and print what is missing.

    .venv/bin/python scripts/check_naplan_reading.py          # all years
    .venv/bin/python scripts/check_naplan_reading.py 5        # one year

Exit 0 only when every passage is valid AND each year meets the bank minimums
(engine/naplan_reading.py). Authors run this until it prints OK.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mentar.engine.naplan_reading import (  # noqa: E402
    SKILLS_BY_YEAR,
    YEARS,
    _questions,
    count_words,
    load_passages,
    validate_bank,
)


def main(argv: list[str]) -> int:
    years = [int(a) for a in argv] or list(YEARS)
    rc = 0
    for year in years:
        errs = validate_bank(year)
        try:
            passages = load_passages(year)
        except RuntimeError:
            passages = ()  # validate_bank has already named the file
        # The report must survive the very passages it reports on: a question that is not
        # a mapping, or a body that YAML read as a number, is a PROBLEM line, not a traceback.
        qs = {p["_source"]: _questions(p) for p in passages}
        skills = Counter(q.get("skill") for v in qs.values() for q in v)
        types = Counter(str(p.get("text_type")) for p in passages)
        print(f"== Year {year}: {len(passages)} passages, {sum(skills.values())} questions")
        print("   text types:", dict(types))
        print("   skills    :", {s: skills.get(s, 0) for s in SKILLS_BY_YEAR[year]})
        for p in passages:
            body = p.get("body") if isinstance(p.get("body"), str) else ""
            print(f"   {p['_source']:<42} {str(p.get('text_type', '?')):<12} {p.get('difficulty', '?')} "
                  f"{count_words(body):>4}w  {len(qs[p['_source']])}q")
        for e in errs:
            print("   PROBLEM:", e)
        rc |= bool(errs)
    print("OK" if rc == 0 else "PROBLEMS FOUND")
    return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
