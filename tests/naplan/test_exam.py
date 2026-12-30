"""The rules that make exam mode a test rather than practice (mentar.naplan).

    python3 -m pytest tests/naplan/test_exam.py
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
from datetime import UTC, datetime, timedelta

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from mentar.engine.naplan_items import STRETCH_NODES
from mentar.naplan import constants as C
from mentar.naplan.assembly import NONCALC_NODES, numeracy_skills
from mentar.naplan.items import ExamItem, score
from mentar.naplan.results import band_for, compute_result
from mentar.naplan.session import ExamError, ExamSession, next_code

T0 = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)


def at(minutes: float = 0, seconds: float = 0) -> datetime:
    return T0 + timedelta(minutes=minutes, seconds=seconds)


def begun(year: int = 5, domain: str = "numeracy", seed: int = 1) -> ExamSession:
    exam = ExamSession.new(year, domain, seed, T0)
    exam.start(T0)
    exam.begin_section(T0)
    return exam


def right(item: ExamItem) -> str:
    """The response a child who knows it would send."""
    if item.kind == "order":
        order = item.answer.split("|")
        return ",".join(str(order.index(v) + 1) for v in item.choices)
    return item.answer


def fill(exam: ExamSession, fraction: float, when: datetime = T0) -> None:
    """Answer the newest testlet, the first `fraction` of it correctly, the rest blank."""
    items = [ExamItem.from_dict(d) for d in exam.section["testlets"][-1]["items"]]
    for n, item in enumerate(items):
        exam.answer(item.uid, right(item) if n < round(fraction * len(items)) else "", False, when)


def run(exam: ExamSession, fraction: float) -> ExamSession:
    while exam.screen != "finished":
        if exam.screen == "section_intro":
            exam.begin_section(T0)
        elif exam.screen == "section_end":
            exam.finish_section(T0)
        else:
            fill(exam, fraction)
            exam.advance(T0)
    return exam


# ── routing ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("stage,code,fraction,expected", [
    (1, "A", 0.75, "D"), (1, "A", 0.74, "B"), (1, "A", 0.45, "B"), (1, "A", 0.44, "C"), (1, "A", 0.0, "C"),
    (2, "D", 0.65, "F"), (2, "D", 0.64, "E"), (2, "B", 0.70, "E"), (2, "B", 0.69, "C"),
    (2, "C", 0.60, "B"), (2, "C", 0.59, "C"),
])
def test_routing_thresholds(stage, code, fraction, expected):
    assert next_code(stage, code, fraction) == expected


def test_every_reachable_code_can_be_built_for_every_year_and_domain():
    for year in C.YEARS:
        for domain in C.DOMAINS:
            for fraction in (1.0, 0.5, 0.0):
                for seed in range(8):
                    done = run(_started(year, domain, seed), fraction)
                    assert done.state["status"] == "completed", (year, domain, fraction, seed)


def _started(year, domain, seed):
    exam = ExamSession.new(year, domain, seed, T0)
    exam.start(T0)
    return exam


def test_changing_an_earlier_answer_does_not_re_route():
    exam = begun()
    first = exam.section["testlets"][0]["items"]
    exam.advance(T0)  # nothing answered: easiest set
    assert exam.section["testlets"][1]["code"] == "C"
    for d in first:
        exam.answer(d["uid"], right(ExamItem.from_dict(d)), False, T0)
    assert [t["code"] for t in exam.section["testlets"]] == ["A", "C"]
    assert compute_result(exam.state)["raw_correct"] == len(first), "the corrected answers still score"


# ── clock ────────────────────────────────────────────────────────────────────

def test_deadline_uses_the_real_test_duration():
    for year, minutes in ((3, 45), (5, 50)):
        assert begun(year).seconds_left(T0) == minutes * 60
    assert begun(3, "reading").seconds_left(T0) == 45 * 60
    assert begun(9, "reading").seconds_left(T0) == 65 * 60
    assert begun(7).seconds_left(T0) == 10 * 60


def test_grace_then_refusal_then_the_test_ends():
    exam = begun()  # 50 minutes
    uid = exam.section["testlets"][0]["items"][0]["uid"]
    exam.answer(uid, "1", False, at(50, 3))
    with pytest.raises(ExamError):
        exam.answer(uid, "2", False, at(50, 4))
    assert not exam.tick(at(50, 3))
    assert exam.tick(at(50, 4)) and exam.screen == "finished" and exam.state["status"] == "timed_out"
    assert exam.response(uid)["response"] == "1"


def test_noncalc_time_out_locks_it_and_starts_the_calculator_part():
    exam = begun(7)
    uid = exam.section["testlets"][0]["items"][0]["uid"]
    assert exam.tick(at(11))
    assert exam.screen == "testlet" and exam.section["kind"] == "calc"
    # The calculator part began when the first part ran out (plus grace), not at this request.
    assert exam.state["sections"][0]["locked"] and exam.seconds_left(at(11)) == 55 * 60 - 60 + C.GRACE_SECONDS
    with pytest.raises(ExamError):
        exam.answer(uid, "1", False, at(11))


def test_coming_back_late_after_the_first_part_ran_out_does_not_restart_the_clock():
    """A child away for an hour returns to the time a present child would have, not a fresh 55
    minutes: the calculator part starts when the first part ends, as the intro promises."""
    late = begun(7)
    assert late.tick(at(40))
    assert late.section["kind"] == "calc" and late.seconds_left(at(40)) == (65 - 40) * 60 + C.GRACE_SECONDS
    gone = begun(7)
    assert gone.tick(at(90)) and gone.screen == "finished" and gone.state["status"] == "timed_out"


def test_silence_in_the_first_part_is_not_credited_to_the_second():
    """Crash credit belongs to the part that was running: a window closed during the
    non-calculator part buys no extra calculator time beyond the silence inside it."""
    exam = begun(7)
    exam.heartbeat(at(2))
    exam.tick(at(15))          # back at minute 15: the first part ran out at 10
    exam.heartbeat(at(15))
    start = 10 * 60 + C.GRACE_SECONDS
    silence_in_calc = 15 * 60 - start
    expected = start + 55 * 60 + (silence_in_calc - C.HEARTBEAT_SECONDS) - 15 * 60
    assert exam.seconds_left(at(15)) == expected
    assert exam.state["credit_used"] == silence_in_calc - C.HEARTBEAT_SECONDS


def test_waiting_on_the_calculator_intro_screen_earns_no_credit():
    exam = begun(7)
    exam.heartbeat(at(1))
    exam.advance(at(1))
    exam.finish_section(at(1))   # on to the calculator intro, where no clock runs
    exam.begin_section(at(31))   # half an hour later
    exam.heartbeat(at(31))
    assert exam.seconds_left(at(31)) == 55 * 60 and exam.state["credit_used"] == 0


def test_a_heartbeat_changes_nothing_once_the_test_is_over():
    exam = run(_started(5, "numeracy", 1), 1.0)
    before = json.dumps(exam.state)
    exam.heartbeat(at(5))
    assert json.dumps(exam.state) == before


def test_crash_time_is_given_back_up_to_a_limit():
    exam = begun()
    exam.heartbeat(T0)
    exam.heartbeat(at(0, 20))
    assert exam.seconds_left(T0) == 3000, "a normal beat adds nothing"
    exam.heartbeat(at(10, 20))  # ten minutes of silence
    assert exam.seconds_left(T0) == 3000 + 600 - C.HEARTBEAT_SECONDS
    exam.heartbeat(at(70))  # another hour: only what is left of the 20 minutes
    assert exam.seconds_left(T0) == 3000 + C.MAX_CRASH_CREDIT_SECONDS


def test_no_credit_without_a_heartbeat():
    exam = begun()
    exam.heartbeat(at(30))  # first beat ever (JavaScript was off until now)
    assert exam.seconds_left(T0) == 3000


def test_a_safety_freeze_stops_the_clock():
    exam = begun()
    exam.interrupt(at(5))
    assert not exam.tick(at(500)), "no time-out while interrupted"
    exam.resume(at(65))
    assert exam.seconds_left(at(65)) == 45 * 60


def test_there_is_no_way_for_a_child_to_pause():
    assert not hasattr(ExamSession, "pause")


# ── locking and moving ───────────────────────────────────────────────────────

def test_can_go_back_to_check_until_the_section_is_left():
    exam = begun()
    for _ in range(3):
        exam.advance(T0)
    assert exam.screen == "section_end"
    exam.go_back(T0)
    first = exam.section["testlets"][0]["items"][0]
    exam.answer(first["uid"], first["answer"], True, T0)
    exam.advance_or_end(T0)
    assert exam.screen == "section_end" and len(exam.section["testlets"]) == 3, "checking adds no new set"
    exam.finish_section(T0)
    assert exam.screen == "finished"
    with pytest.raises(ExamError):
        exam.answer(first["uid"], "9", False, T0)


@pytest.mark.parametrize("step", ["begin_section", "advance", "finish_section", "go_back"])
def test_steps_out_of_order_are_refused(step):
    exam = ExamSession.new(5, "numeracy", 1, T0)
    with pytest.raises(ExamError):
        getattr(exam, step)(T0)


def test_unknown_test_is_refused():
    with pytest.raises(ExamError):
        ExamSession.new(4, "numeracy", 1, T0)
    with pytest.raises(ExamError):
        ExamSession.new(5, "spelling", 1, T0)


# ── the questions ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("year", C.YEARS)
@pytest.mark.parametrize("domain", C.DOMAINS)
def test_no_question_is_asked_twice_in_one_test(year, domain):
    for seed in range(10):
        exam = run(_started(year, domain, seed), 1.0)
        items = [d for s in exam.state["sections"] for t in s["testlets"] for d in t["items"]]
        # the right answer is part of what was asked ("Which is a pronoun?" with new words)
        def asked(d):
            if d["kind"] == "mc":
                return d["choices"]["ABCD".index(d["answer"])]
            if d["kind"] in ("order", "pick_word"):
                return "|".join(d["choices"])
            return d["answer"] if d["kind"] in ("dictation", "proofread") else ""
        keys = [(d["passage_title"], d["stem"], str(d["visual"]), asked(d)) for d in items]
        assert len(set(keys)) == len(keys), [k for k in keys if keys.count(k) > 1][:2]
        assert len({d["uid"] for d in items}) == len(items)


@pytest.mark.parametrize("year", C.YEARS)
def test_numeracy_testlets_cover_the_strands(year):
    strand_of = {node: strand for y in C.YEARS for node, _label, strand in numeracy_skills(y)}
    for seed in range(20):
        exam = begun(year, "numeracy", seed)
        if year >= 7:
            assert all(d["node"] in NONCALC_NODES[year] for d in exam.section["testlets"][0]["items"])
            exam.advance(T0)
            exam.finish_section(T0)
            exam.begin_section(T0)
        items = exam.section["testlets"][0]["items"]
        assert len(items) == C.NUMERACY_ITEMS[year]
        groups = {d["group"] for d in items} | {strand_of.get(d["node"]) for d in items}
        assert {"Measurement", "Space"} <= groups and groups & {"Statistics", "Probability"}
        assert groups & {"Number", "Algebra", "Finance"}


def test_same_seed_same_test_different_seed_different_test():
    def stems(seed):
        return [d["stem"] for d in begun(5, "numeracy", seed).section["testlets"][0]["items"]]
    assert stems(3) == stems(3) and stems(3) != stems(4)


def test_reading_testlets_keep_each_passage_together():
    exam = begun(5, "reading")
    titles = [d["passage_title"] for d in exam.section["testlets"][0]["items"]]
    assert len(set(titles)) == C.PASSAGES_PER_TESTLET
    assert titles == sorted(titles, key=titles.index), "a passage's questions are consecutive"


def test_state_is_plain_json_and_survives_a_round_trip():
    exam = begun()
    fill(exam, 0.5)
    copy = ExamSession(json.loads(json.dumps(exam.state)))
    copy.advance(T0)
    exam.advance(T0)
    assert json.dumps(copy.state) == json.dumps(exam.state)


# ── marking and results ──────────────────────────────────────────────────────

def _item(**kw) -> ExamItem:
    base = dict(uid="q", kind="text", stem="s", answer="12", answer_type="int", checker="int_exact",
                group="g", node="n")
    return ExamItem(**{**base, **kw})


def test_marking_is_strict_and_never_crashes():
    assert score(_item(), " 12 ")
    for wrong in ("", None, "13", "12 or 13", "twelve-ish", "x" * 500):
        assert not score(_item(), wrong), wrong
    mc = _item(kind="mc", answer="B", answer_type="mc4", checker="mc_choice")
    assert score(mc, "b") and not score(mc, "A")


def test_a_harder_path_scores_higher_and_the_bands_follow():
    high = compute_result(run(_started(5, "numeracy", 1), 1.0).state)
    low = compute_result(run(_started(5, "numeracy", 1), 0.0).state)
    assert high["weighted"] == 1.0 and high["band"] == "Exceeding" and high["pathway"] == "A-D-F"
    assert low["weighted"] == 0.0 and low["band"] == "Needs additional support" and low["practise_next"]
    assert band_for(0.75) == "Exceeding" and band_for(0.5) == "Strong" and band_for(0.3) == "Developing"


def _finished(year, domain, path, share):
    """A finished state with the given path, answering `share` of all questions correctly."""
    state = run(_started(year, domain, 2), 1.0).state
    testlets = state["sections"][-1]["testlets"]
    for testlet, code in zip(testlets, path, strict=True):
        testlet["code"] = code
    items = [ExamItem.from_dict(d) for t in testlets for d in t["items"]]
    for n, item in enumerate(items):
        state["responses"][item.uid] = {"response": right(item) if n < round(share * len(items)) else "",
                                        "flagged": False}
    return compute_result(state)


@pytest.mark.parametrize("path,share,band", [
    ("ABC", 0.70, "Strong"),                      # 21 of 30: was shown as "Developing"
    ("ABC", 0.67, "Strong"),
    ("ABE", 0.80, "Exceeding"),
    ("ADF", 0.67, "Strong"),
    ("ADF", 0.70, "Exceeding"),                   # the hard sets count extra
    ("ACC", 0.43, "Developing"),
    ("ACC", 0.23, "Needs additional support"),
    ("ADF", 0.20, "Needs additional support"),
])
def test_the_level_follows_the_share_correct(path, share, band):
    result = _finished(5, "reading", path, share)
    assert result["band"] == band, (result["percent"], result["weighted"])


def test_the_same_share_scores_higher_on_a_harder_path():
    assert _finished(5, "reading", "ADF", 0.6)["weighted"] > _finished(5, "reading", "ACC", 0.6)["weighted"]


def test_unreached_sets_count_against_the_score():
    exam = begun()
    fill(exam, 1.0)
    exam.tick(at(60))
    result = compute_result(exam.state)
    assert result["raw_correct"] == 14 and result["raw_total"] == 14
    assert result["weighted"] == pytest.approx(14 / 42, abs=1e-4), "two sets of three never reached"
    # The share shown beside the level is out of the whole test, not "14 of 14 (100%)".
    assert result["expected"] == 42 and result["not_reached"] == 28 and result["percent"] == 33


def test_the_nudge_only_moves_a_level_a_little():
    for path in ("ABC", "ABE", "ACC", "ACB", "ADE", "ADF"):
        for share in (0.0, 0.3, 0.5, 0.75, 1.0):
            result = _finished(5, "reading", path, share)
            assert abs(result["weighted"] - result["raw_correct"] / result["expected"]) <= 0.1 + 1e-4, (path, share)


@pytest.mark.parametrize("year", C.YEARS)
def test_the_first_set_has_no_stretch_skills_and_the_hard_sets_do(year):
    for seed in range(15):
        exam = begun(year, "numeracy", seed)
        if year >= 7:
            assert not {d["node"] for d in exam.section["testlets"][0]["items"]} & STRETCH_NODES
            fill(exam, 1.0)  # the calculator part's first routing counts this part too
            exam.advance(T0)
            exam.finish_section(T0)
            exam.begin_section(T0)
        assert not {d["node"] for d in exam.section["testlets"][0]["items"]} & STRETCH_NODES
        fill(exam, 1.0)
        exam.advance(T0)
        fill(exam, 1.0)
        exam.advance(T0)
        assert [t["code"] for t in exam.section["testlets"]] == ["A", "D", "F"]
        hard = [d["node"] for d in exam.section["testlets"][2]["items"]]
        # At least half, or (Year 9, three stretch skills, each asked at most twice) every
        # stretch skill the year has: more would mean one skill filling the set.
        own_stretch = sum(n.startswith(f"nap{year}n_") for n in STRETCH_NODES)
        assert sum(n in STRETCH_NODES for n in hard) >= min(len(hard) // 2, own_stretch), hard


@pytest.mark.parametrize("year", C.YEARS)
def test_no_question_comes_from_a_year_above(year):
    for seed in range(10):
        exam = run(_started(year, "numeracy", seed), 1.0)
        for section in exam.state["sections"]:
            for testlet in section["testlets"]:
                for d in testlet["items"]:
                    if d["node"].startswith("nap"):
                        assert int(d["node"][3]) <= year, d["node"]


def test_year_3_tests_have_no_probability_and_scatterplots_only_in_the_hardest_set():
    for seed in range(25):
        for year, fraction in ((3, 1.0), (3, 0.0), (9, 1.0), (9, 0.6), (9, 0.0)):
            exam = run(_started(year, "numeracy", seed), fraction)
            for testlet in exam.state["sections"][-1]["testlets"]:
                nodes = {d["node"] for d in testlet["items"]}
                assert "nap3n_chance" not in nodes
                if testlet["code"] != "F":
                    assert "nap9n_scatter" not in nodes, (testlet["code"], seed)


# ── conventions of language ──────────────────────────────────────────────────

@pytest.mark.parametrize("year", C.YEARS)
def test_spelling_is_heard_then_proofread_and_never_shows_the_word(year):
    exam = begun(year, "conventions")
    for stage in (1, 2, 3):
        items = [ExamItem.from_dict(d) for d in exam.section["testlets"][-1]["items"]]
        assert len(items) == C.SPELLING_ITEMS[year]
        for item in items:
            assert item.kind == ("dictation" if stage < 3 else "proofread")
            shown = item.stem.lower().replace("\n", " ")
            assert item.answer.lower() not in re.findall(r"[a-z]+", shown), shown
            if item.kind == "dictation":
                assert item.say.startswith(item.answer + ". ") and item.say.endswith(f" {item.answer}.")
        exam.advance(T0)
    assert exam.screen == "section_end"


def test_spelling_locks_and_grammar_shares_the_one_clock():
    exam = begun(5, "conventions")
    first = exam.section["testlets"][0]["items"][0]["uid"]
    for _ in range(3):
        exam.advance(at(10))
    exam.finish_section(at(20))
    assert exam.screen == "testlet" and exam.section["kind"] == "grammar", "no second start page"
    assert exam.seconds_left(at(20)) == 30 * 60
    with pytest.raises(ExamError):
        exam.answer(first, "x", False, at(20))
    assert exam.tick(at(51)) and exam.state["status"] == "timed_out"


def test_crash_credit_moves_the_shared_clock_once():
    exam = begun(5, "conventions")
    exam.heartbeat(T0)
    exam.heartbeat(at(5, 20))
    assert exam.seconds_left(T0) == 3000 + 300
    assert len({s["deadline"] for s in exam.state["sections"] if s["deadline"]}) == 1


def test_spelling_is_marked_exactly():
    item = _item(kind="dictation", answer="because", answer_type="word", checker="word")
    assert score(item, " Because ") and not score(item, "becuase") and not score(item, "because of")


@pytest.mark.parametrize("year", C.YEARS)
def test_a_full_conventions_test_and_its_result(year):
    for seed in range(12):
        exam = run(_started(year, "conventions", seed), 1.0)
        result = compute_result(exam.state)
        total = 3 * (C.SPELLING_ITEMS[year] + C.GRAMMAR_ITEMS[year])
        assert result["raw_total"] == total == result["raw_correct"] and result["band"] == "Exceeding"
        assert set(result["groups"]) == {"spelling", "grammar and punctuation"}
        words = [d["answer"] for t in exam.state["sections"][0]["testlets"] for d in t["items"]]
        assert len(set(words)) == len(words), "a word was asked twice"


@pytest.mark.parametrize("year", C.YEARS)
def test_no_proofreading_sentence_spells_out_another_word_of_the_part(year):
    """Every answer of the spelling part stays open while proofreading is on the page, so a
    sentence showing "school" (or "everyone", for "every") gives a child that answer."""
    for seed in range(150):
        exam = begun(year, "conventions", seed)
        for stage in (1, 2):
            fill(exam, (0.0, 0.5, 1.0)[seed % 3] if stage == 1 else (seed % 7) / 6)
            exam.advance(T0)
        items = [d for t in exam.section["testlets"] for d in t["items"]]
        words = [d["answer"].casefold() for d in items]
        assert "answer" not in words, "the page itself prints 'Your answer'"
        for d in items:
            if d["kind"] == "proofread":
                shown = d["stem"].split("\u201c", 1)[1].casefold()
                assert not [w for w in words if w != d["answer"].casefold() and w in shown], (seed, shown)


@pytest.mark.parametrize("year", C.YEARS)
def test_every_passage_has_enough_questions_for_its_share_of_a_set(year):
    from mentar.engine.naplan_reading import load_passages
    need = -(-C.READING_ITEMS[year] // C.PASSAGES_PER_TESTLET)
    short = [p["id"] for p in load_passages(year) if len(p["questions"]) < need]
    assert not short, f"a reading set would be shorter than {C.READING_ITEMS[year]}: {short}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


@pytest.mark.parametrize("year", C.YEARS)
def test_no_skill_fills_a_set(year):
    """Year 9's only Number-strand stretch skill was index laws, and a stretch slot looked in
    its own strand first: index laws took up to 7 of the 16 questions in a hard set."""
    import random

    from mentar.naplan.assembly import _LEVEL_MIX, numeracy_testlet
    for code in _LEVEL_MIX:
        if code == "A0" and year < 7:
            continue
        size = C.NONCALC_ITEMS if code == "A0" else C.NUMERACY_ITEMS[year]
        for seed in range(150):
            nodes = [i.node for i in numeracy_testlet(year, code, size, random.Random(seed), set(), "x")]
            assert max(nodes.count(n) for n in nodes) <= 2, (code, seed, sorted(nodes))


def test_the_year_2_skills_are_listed_once_under_their_real_strand():
    from mentar.naplan.assembly import _pool
    rows = _pool(1)
    ids = [r[0] for r in rows]
    assert len(ids) == len(set(ids)), ids
    gens = [r[3] for r in rows]
    assert len(gens) == len(set(gens)), "the same generator twice under two names"
    strand = {r[0]: r[2] for r in rows}
    assert strand["au2_time_oclock"] == strand["au2_length_compare"] == "Measurement"
    assert strand["au2_position_words"] == "Space"


@pytest.mark.parametrize("year", (7, 9))
def test_probability_is_in_the_first_set_pool(year):
    """Probability is 5-10% of the Year 7 and 9 tests (framework Table 11). Year 9's only
    probability skill (two-stage chance, Year 8 content, at level) was marked stretch."""
    own = [n for n, _label, strand in numeracy_skills(year) if strand == "Probability"]
    assert [n for n in own if n not in STRETCH_NODES], own
