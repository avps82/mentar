"""What a finished practice test showed. INDICATIVE ONLY: these are not NAPLAN results.

Scores are uncalibrated. A harder path is worth more because every answer is weighted by its
testlet and compared with the hardest possible path (see constants.WEIGHTS).
"""

from __future__ import annotations

from mentar.naplan import constants as C
from mentar.naplan.items import ExamItem, score

NOTICE = ("This is a Mentar practice test in the style of NAPLAN. It is not a NAPLAN result, it is not "
          "calibrated against other students, and it should not be used for school decisions.")


def band_for(weighted: float) -> str:
    return next(name for minimum, name in C.BANDS if weighted >= minimum)


def _top_path_points(state: dict) -> float:
    points = 0.0
    for section in state["sections"]:
        kind = section["kind"]
        if kind == "noncalc":
            points += C.NONCALC_ITEMS * C.WEIGHTS["A0"]
            continue
        taken = section["testlets"]
        for stage, code in enumerate(C.TOP_PATH):
            if kind == "reading":  # testlet length varies with the passages: use what was served
                size = len(taken[min(stage, len(taken) - 1)]["items"]) if taken else 10
            else:
                size = C.NUMERACY_ITEMS[state["year"]]
            points += size * C.WEIGHTS[code]
    return points


def compute_result(state: dict) -> dict:
    raw_correct = raw_total = 0
    earned = 0.0
    groups: dict[str, list[int]] = {}
    nodes: dict[str, list[int]] = {}
    pathway = []
    for section in state["sections"]:
        pathway.append("-".join(t["code"] for t in section["testlets"]) or "not reached")
        for testlet in section["testlets"]:
            for data in testlet["items"]:
                item = ExamItem.from_dict(data)
                ok = score(item, state["responses"].get(item.uid, {}).get("response"))
                raw_total += 1
                raw_correct += ok
                earned += ok * C.WEIGHTS[testlet["code"]]
                for table, key in ((groups, item.group), (nodes, item.node)):
                    tally = table.setdefault(key, [0, 0])
                    tally[0] += ok
                    tally[1] += 1
    possible = _top_path_points(state)
    weighted = min(1.0, earned / possible) if possible else 0.0
    weakest = sorted((n for n, (ok, total) in nodes.items() if ok < total),
                     key=lambda n: (nodes[n][0] / nodes[n][1], -nodes[n][1], n))[:5]
    return {
        "raw_correct": raw_correct, "raw_total": raw_total, "weighted": round(weighted, 4),
        "band": band_for(weighted), "pathway": " | ".join(pathway),
        "groups": {k: {"correct": v[0], "total": v[1]} for k, v in sorted(groups.items())},
        "practise_next": weakest,
        # for the grown-up: a closed window gets time back, and that is in the child's hands
        "minutes_given_back": round(state.get("credit_used", 0) / 60),
    }
