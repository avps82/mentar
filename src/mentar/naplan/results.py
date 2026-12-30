"""What a finished practice test showed. INDICATIVE ONLY: these are not NAPLAN results.

Scores are uncalibrated. The level is mainly the share of questions correct, nudged up or down a
little by how hard the sets reached were (constants.PATH_NUDGE), so a middling score stays a
middling level.
"""

from __future__ import annotations

from mentar.naplan import constants as C
from mentar.naplan.items import ExamItem, score
from mentar.naplan.special import writing_counts

NOTICE = ("This is a Mentar practice test in the style of NAPLAN. It is not a NAPLAN result, it is not "
          "calibrated against other students, and it should not be used for school decisions.")


def band_for(weighted: float) -> str:
    return next(name for minimum, name in C.BANDS if weighted >= minimum)


def _expected_questions(state: dict) -> int:
    """How many questions a complete test has: sets never reached count as not answered."""
    total = 0
    for section in state["sections"]:
        if section["kind"] == "noncalc":
            total += C.NONCALC_ITEMS
            continue
        taken = section["testlets"]
        for stage in range(C.STAGES):
            if stage < len(taken):
                total += len(taken[stage]["items"])
            else:
                sizes = {"reading": C.READING_ITEMS, "spelling": C.SPELLING_ITEMS,
                         "grammar": C.GRAMMAR_ITEMS}.get(section["kind"], C.NUMERACY_ITEMS)
                total += sizes[state["year"]]
    return total


def _nudge(state: dict) -> float:
    staged = [s for s in state["sections"] if s["kind"] != "noncalc"]
    codes = [t["code"] for s in staged for t in s["testlets"][1:]]
    return sum(C.PATH_NUDGE[c] for c in codes) / ((C.STAGES - 1) * len(staged)) if codes else 0.0


def pause_summary(state: dict) -> dict:
    pauses = state.get("pauses", [])
    now = bool(state.get("paused"))  # a pause that has not ended yet counts, but has no length
    return {"pauses": len(pauses) + now, "paused_now": now,
            "stopped": bool(state.get("stopped")),
            "paused_minutes": round(sum(p["seconds"] for p in pauses) / 60)}


def compute_result(state: dict) -> dict:
    if state["domain"] == "writing":  # read by a person: no score and no level
        item = next((d for s in state["sections"] for t in s["testlets"] for d in t["items"]), None)
        text = state["responses"].get(item["uid"], {}).get("response", "") if item else ""
        return {
            **pause_summary(state),
            "writing": writing_counts(text), "text": text, "prompt": item["stem"] if item else "",
            "form": item["group"] if item else "",
        }
    raw_correct = raw_total = 0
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
                for table, key in ((groups, item.group), (nodes, item.node)):
                    tally = table.setdefault(key, [0, 0])
                    tally[0] += ok
                    tally[1] += 1
    expected = _expected_questions(state)
    weighted = min(1.0, max(0.0, raw_correct / expected + _nudge(state))) if expected else 0.0
    weakest = sorted((n for n, (ok, total) in nodes.items() if ok < total),
                     key=lambda n: (nodes[n][0] / nodes[n][1], -nodes[n][1], n))[:5]
    return {
        "raw_correct": raw_correct, "raw_total": raw_total, "weighted": round(weighted, 4),
        # out of the whole test, as the level is: a test cut short must not read "8 of 8 (100%)"
        "expected": expected, "not_reached": expected - raw_total,
        "percent": round(100 * raw_correct / expected) if expected else 0,
        "band": band_for(weighted), "pathway": " | ".join(pathway),
        "groups": {k: {"correct": v[0], "total": v[1]} for k, v in sorted(groups.items())},
        "practise_next": weakest,
        # for the grown-up: a closed window gets time back, and that is in the child's hands
        "minutes_given_back": round(state.get("credit_used", 0) / 60),
        **pause_summary(state),
    }
