"""NAPLAN-style reading bank: validator rules, the shipped passages, and the generators.

The passages are ORIGINAL (ACARA owns the real NAPLAN reading texts; see
docs/CONTENT_LICENSES.md section 2c). The validator is the gate an author works against, so
its rules are tested on deliberately broken passages.
"""

from __future__ import annotations

import collections
import copy
import pathlib
import random
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from mentar.engine import naplan_items as ni
from mentar.engine import naplan_reading as nr
from mentar.engine.itemgen import ItemGenerator

REPO = pathlib.Path(__file__).resolve().parents[2]
YEARS = nr.YEARS


def _good() -> dict:
    """A small valid Year 5 passage the mutation tests break one rule at a time."""
    body = ("The tide pulled back and left the rock pool glittering. Small crabs hurried between the "
            "stones while a starfish held tight to the wall of the pool.\n\n"
            "Ella crouched down and watched. She counted four crabs, then five, then lost count "
            "when a wave rushed in and refilled the pool. " * 2 + "\n\n"
            "When the sun dipped, she carried her bucket home and promised to visit again.\n\n"
            "The next morning the sky was grey and the wind blew hard along the sand, but the pool "
            "was still there, calm and clear, waiting for the next tide to bring its small visitors.")
    return {
        "schema": nr.SCHEMA, "id": "y5-narr-test-01", "year": 5, "text_type": "narrative",
        "title": "The Rock Pool", "difficulty": "C", "body": body, "word_count": nr.count_words(body),
        "author": "mentar", "provenance": "original", "created": "2026-12-29",
        "questions": [
            {"id": "q1", "skill": "find_info", "kind": "mc", "stem": "How many crabs did Ella count first?",
             "choices": ["Three", "Four", "Five", "Six"], "answer": "B", "evidence": "She counted four crabs"},
            {"id": "q2", "skill": "inference", "kind": "mc", "stem": "Why did Ella lose count?",
             "choices": ["She was bored", "A wave refilled the pool", "The crabs hid", "She was called home"],
             "answer": "B", "evidence": "when a wave rushed in and refilled the pool"},
            {"id": "q3", "skill": "purpose", "kind": "mc", "stem": "Why did Ella promise to visit again?",
             "choices": ["She enjoyed it", "She lost her bucket", "She was told to", "She wanted a prize"],
             "answer": "A", "evidence": "promised to visit again"},
        ],
    }


def _errs(p: dict, year: int = 5) -> list[str]:
    return nr.validate_passage(p, year, "t")


def test_the_reference_passage_is_valid():
    assert _errs(_good()) == []


def _mut(path: str, value):
    def apply(p):
        node, parts = p, path.split(".")
        for part in parts[:-1]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        last = parts[-1]
        if isinstance(node, list):
            node[int(last)] = value
        else:
            node[last] = value
        return p
    return apply


MUTATIONS = {
    "wrong schema": (_mut("schema", "x/1"), "schema"),
    "bad id": (_mut("id", "Bad Id"), "id must"),
    "id year mismatch": (_mut("id", "y3-narr-test-01"), "id must start"),
    "wrong year": (_mut("year", 3), "year must be 5"),
    "bad text type": (_mut("text_type", "essay"), "text_type"),
    "bad difficulty": (_mut("difficulty", "Z"), "difficulty"),
    "created in the future": (_mut("created", "2999-01-01"), "future"),
    "created not a date": (_mut("created", "soon"), "created must"),
    "not original": (_mut("provenance", "adapted"), "provenance"),
    "branding in title": (_mut("title", "A NAPLAN Test"), "branding"),
    "markdown in body": (_mut("body", "Some *bold* text.\n\nMore."), "plain text"),
    "word count lies": (_mut("word_count", 999), "word_count"),
    "too few questions": (lambda p: p.update(questions=p["questions"][:2]) or p, "3 to 5"),
    "too many questions": (lambda p: p.update(questions=p["questions"] * 2) or p, "3 to 5"),
    "skill not allowed this year": (_mut("questions.0.skill", "compare"), "not allowed"),
    "not mc": (_mut("questions.0.kind", "hot_text"), "kind must"),
    "duplicate choices": (_mut("questions.0.choices", ["Three", "Three", "Five", "Six"]), "4 distinct"),
    "three choices": (_mut("questions.0.choices", ["Three", "Four", "Five"]), "4 distinct"),
    "answer letter invalid": (_mut("questions.0.answer", "E"), "answer must"),
    "evidence not in body": (_mut("questions.0.evidence", "She counted nine crabs"), "verbatim"),
    "no evidence": (_mut("questions.0.evidence", ""), "evidence"),
    "no find_info": (_mut("questions.0.skill", "purpose"), "find_info"),
    "no inference": (_mut("questions.1.skill", "purpose"), "inference"),
    "two vocab": (lambda p: [p["questions"][0].update(skill="find_info"),
                             p["questions"][1].update(skill="inference"),
                             p["questions"].append({**copy.deepcopy(p["questions"][2]), "id": "q4", "skill": "vocab",
                                                    "stem": "What does carried mean here?"}),
                             p["questions"][2].update(skill="vocab")] and p, "at most one vocab"),
    "duplicate question id": (_mut("questions.1.id", "q1"), "duplicate question id"),
    "no paragraph breaks": (lambda p: p.update(body=p["body"].replace("\n\n", " "),
                                               word_count=nr.count_words(p["body"])) or p, "paragraph"),
    "too long for practice": (lambda p: p.update(body=(p["body"] + "\n\n") * 6,
                                                 word_count=nr.count_words(p["body"] * 6)) or p, "practice maximum"),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_validator_rejects(name):
    mutate, needle = MUTATIONS[name]
    errs = _errs(mutate(copy.deepcopy(_good())))
    assert any(needle in e for e in errs), f"{name}: expected a problem mentioning {needle!r}, got {errs}"


# ── the shipped bank ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("year", YEARS)
def test_the_shipped_bank_is_valid(year):
    assert nr.validate_bank(year) == []


def test_passage_ids_are_unique_across_years():
    ids = [p["id"] for y in YEARS for p in nr.load_passages(y)]
    assert len(ids) == len(set(ids)) >= 24


@pytest.mark.parametrize("year", YEARS)
def test_correct_answers_are_spread_and_not_given_away_by_length(year):
    """Test-wise children pick the longest choice and the most common letter."""
    qs = [q for p in nr.load_passages(year) for q in p["questions"]]
    pos = collections.Counter(q["answer"] for q in qs)
    assert all(0.15 <= pos[a] / len(qs) <= 0.35 for a in "ABCD"), dict(pos)
    longest = 0
    for q in qs:
        lens = [len(str(c)) for c in q["choices"]]
        a = ord(q["answer"]) - 65
        longest += lens[a] == max(lens) and lens.count(max(lens)) == 1
    assert longest / len(qs) <= 0.30, f"correct is the single longest choice in {longest}/{len(qs)}"


def test_no_two_passages_share_a_long_run_of_words():
    """Catches accidental duplication or a passage copied from another (12-word shingles)."""
    seen: dict[tuple, str] = {}
    for y in YEARS:
        for p in nr.load_passages(y):
            w = re.findall(r"[a-z']+", p["body"].lower())
            for i in range(len(w) - 11):
                sh = tuple(w[i:i + 12])
                other = seen.setdefault(sh, p["id"])
                assert other == p["id"], f"{p['id']} repeats a 12-word run from {other}: {' '.join(sh)}"


def test_no_passage_contains_a_listed_real_naplan_fragment():
    lines = (REPO / "tests" / "fixtures" / "naplan_no_copy_list.txt").read_text(encoding="utf-8").splitlines()
    banned = [ln.strip().lower() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    for y in YEARS:
        for p in nr.load_passages(y):
            text = (p["title"] + " " + p["body"] + " " + " ".join(q["stem"] for q in p["questions"])).lower()
            assert next((b for b in banned if b in text), None) is None, p["id"]


@pytest.mark.parametrize("year", YEARS)
def test_paired_text_questions_only_use_compare_where_two_texts_exist(year):
    for p in nr.load_passages(year):
        has_pair = "Text A" in p["body"] and "Text B" in p["body"]
        for q in p["questions"]:
            if q["skill"] == "compare":
                assert has_pair, f"{p['id']}/{q['id']}: compare question without Text A and Text B"


# ── generators ───────────────────────────────────────────────────────────────────────

READING_NODES = [(src, nid) for src, gens in ni.NAPLAN_ITEM_SOURCES.items() if src.endswith("_reading")
                 for nid in gens]


def _draw(src, nid, n, seed=0):
    g = ItemGenerator({nid: ni.NAPLAN_ITEM_SOURCES[src][nid]}, rng=random.Random(seed))
    return [g.sample(nid) for _ in range(n)]


def test_reading_nodes_match_the_skills_per_year():
    for year in YEARS:
        got = set(ni.NAPLAN_ITEM_SOURCES[f"naplan_y{year}_reading"])
        assert got == {f"nap{year}r_{s}" for s in nr.SKILLS_BY_YEAR[year]}


@pytest.mark.parametrize("src,nid", READING_NODES)
def test_every_reading_node_draws_a_passage_question(src, nid):
    year, skill = int(src.split("_")[1][1:]), nid.split("_", 1)[1]
    pool = {(p["id"], q["id"]) for p, q in nr.questions_for(year, skill)}
    assert len(pool) >= nr.MIN_QUESTIONS_PER_SKILL
    for it in _draw(src, nid, 60):
        assert it.answer_type == "mc4" and len(set(it.choices)) == 4
        assert it.method_steps and it.method_steps[0] == "READING"
        assert it.method_steps[-1] == f"Answer: {it.choices[ord(it.answer) - 65]}"


def test_the_marked_answer_is_the_authored_correct_choice_after_shuffling():
    for year in YEARS:
        for skill in nr.SKILLS_BY_YEAR[year]:
            fn = ni.NAPLAN_ITEM_SOURCES[f"naplan_y{year}_reading"][f"nap{year}r_{skill}"]
            truth = {(p["title"], q["stem"].strip()): q["choices"][ord(q["answer"]) - 65]
                     for p, q in nr.questions_for(year, skill)}
            gen = ItemGenerator({"x": fn}, rng=random.Random(2))
            for _ in range(80):
                it = gen.sample("x")
                title = it.stem.split("\n\n", 1)[0]
                stem = it.stem.rsplit("\n\n", 1)[1]
                assert it.choices[ord(it.answer) - 65] == truth[(title, stem)]


def test_the_question_carries_the_whole_passage_and_its_evidence_is_in_it():
    # Every node, and enough draws to deal each node's whole deck (pools are 5-12): this
    # covered only the first 12 of 30 nodes, so Years 7 and 9 were never checked.
    for src, nid in READING_NODES:
        year, skill = int(src.split("_")[1][1:]), nid.split("_", 1)[1]
        for it in _draw(src, nid, len(nr.questions_for(year, skill))):
            # the passage body only: the question line after it must not supply the evidence
            body_part = it.stem.split("\n\n", 1)[1].rsplit("\n\n", 1)[0]
            ev = re.search(r'The text says: "(.+)"', it.method_steps[2]).group(1)
            assert nr._norm(ev) in nr._norm(body_part)
            assert "**" not in it.stem, "bold markers would be shown as an exponent"
            assert it.stem.count("\n\n") >= 3


def test_choice_order_is_shuffled_so_the_letter_varies():
    letters = collections.Counter(i.answer for i in _draw("naplan_y5_reading", "nap5r_find_info", 200))
    assert set(letters) == set("ABCD") and min(letters.values()) > 20


def test_every_question_is_seen_before_any_repeats():
    """Pools are only 5-12 questions, smaller than the app's 8-draw window, so the generator
    deals from a shuffled deck: within each full pass every question appears exactly once."""
    for src, nid in READING_NODES:
        year, skill = int(src.split("_")[1][1:]), nid.split("_", 1)[1]
        pool = len(nr.questions_for(year, skill))
        gen = ItemGenerator({nid: ni.NAPLAN_ITEM_SOURCES[src][nid]}, rng=random.Random(9))
        seq = [gen.sample(nid).stem for _ in range(pool * 4)]
        for lap in range(4):
            chunk = seq[lap * pool:(lap + 1) * pool]
            assert len(set(chunk)) == pool, f"{nid}: lap {lap} repeated a question before showing them all"


def test_a_reshuffle_does_not_serve_the_same_question_straight_away():
    for src, nid in READING_NODES:
        year, skill = int(src.split("_")[1][1:]), nid.split("_", 1)[1]
        pool = len(nr.questions_for(year, skill))
        gen = ItemGenerator({nid: ni.NAPLAN_ITEM_SOURCES[src][nid]}, rng=random.Random(5))
        seq = [gen.sample(nid).stem for _ in range(pool * 8)]
        gap = min(pool // 2, 8)
        for k in range(len(seq) - gap):
            assert seq[k + gap] not in seq[k:k + gap], f"{nid}: a question came back within {gap} draws"


def test_two_sessions_deal_independently():
    a = ItemGenerator({"x": ni.NAPLAN_ITEM_SOURCES["naplan_y5_reading"]["nap5r_find_info"]}, rng=random.Random(1))
    b = ItemGenerator({"x": ni.NAPLAN_ITEM_SOURCES["naplan_y5_reading"]["nap5r_find_info"]}, rng=random.Random(1))
    first_a = [a.sample("x").stem for _ in range(4)]
    first_b = [b.sample("x").stem for _ in range(4)]
    assert first_a == first_b, "same seed, separate sessions: identical deals (no shared state)"


def test_reading_generators_are_marked_passage_based_for_the_leak_sweep():
    for _src, gens in ((s, g) for s, g in ni.NAPLAN_ITEM_SOURCES.items() if s.endswith("_reading")):
        assert all(getattr(f, "passage_based", False) for f in gens.values())


def test_a_missing_skill_fails_loudly_not_silently():
    fn = ni.make_reading_gen(3, "compare")  # no Year 3 compare questions exist
    with pytest.raises(LookupError):
        fn(random.Random(0))


def test_itemgen_skips_the_reroll_window_only_for_self_dealing_generators():
    calls = {"plain": 0, "deck": 0}

    def plain(rng):
        calls["plain"] += 1
        return ("int", "int_exact", "What is 1 + 1?", "2")

    def deck(rng):
        calls["deck"] += 1
        return ("int", "int_exact", "What is 1 + 1?", "2")
    deck.deals_own_deck = True

    gen = ItemGenerator({"p": plain, "d": deck}, rng=random.Random(0))
    for _ in range(2):  # second draw is a "repeat" of the first
        gen.sample("p")
        gen.sample("d")
    assert calls["deck"] == 2, "a self-dealing generator must be called once per sample"
    assert calls["plain"] > 2, "ordinary generators still re-roll against the no-repeat window"


# ── audit 2026-12-29: gaps found by an independent review ─────────────────────────────

def test_help_examples_do_not_deal_cards_from_the_live_deck():
    """The Help flow asks the item source for a worked example (controller._worked_example_for,
    up to 8 draws per press). ItemGenerator.example() promises not to consume the session's
    questions; for a self-dealing generator a draw from the session rng would pop a card from the
    live deck, so after two Help presses at the end of a lap the question just answered could be
    dealt again straight away."""
    for src, nid in READING_NODES:
        year, skill = int(src.split("_")[1][1:]), nid.split("_", 1)[1]
        pool = len(nr.questions_for(year, skill))
        gen = ItemGenerator({nid: ni.NAPLAN_ITEM_SOURCES[src][nid]}, rng=random.Random(3))
        seq = []
        for _ in range(pool * 3):
            seq.append(gen.sample(nid).stem)
            gen.example(nid)
            gen.example(nid)
        for lap in range(3):
            chunk = seq[lap * pool:(lap + 1) * pool]
            assert len(set(chunk)) == pool, f"{nid}: Help examples ate live questions in lap {lap}"


def test_the_explanation_card_names_the_question_it_answers():
    """A sibling's card is handed to the LLM as the worked example; without the question line it
    read 'The text says: ... Answer: a hot, sunny day' with no question to work through."""
    for src, nid in READING_NODES:
        for it in _draw(src, nid, 3):
            question = it.stem.rsplit("\n\n", 1)[1]
            assert f"Question: {question}" in it.method_steps


GAP_MUTATIONS = {
    "one-word evidence": (_mut("questions.0.evidence", "crabs"), "evidence is too short"),
    "choices equal after punctuation": (_mut("questions.0.choices", ["Three", "Four", "Four.", "Six"]), "4 distinct"),
    "a choice is quoted in the stem": (_mut("questions.1.stem", "Did Ella lose count because a wave refilled the pool?"),
                                       "word-for-word in the stem"),
    "non-text choice (YAML number)": (_mut("questions.0.choices", [3, 4, 5, 6]), "must be text"),
    "compare without two texts": (lambda p: p.__setitem__("year", 9) or p.__setitem__("id", "y9-narr-test-01")
                                  or p["questions"][2].update(skill="compare") or p, "Text A and Text B"),
}


@pytest.mark.parametrize("name", sorted(GAP_MUTATIONS))
def test_validator_rejects_audit_gaps(name):
    mutate, needle = GAP_MUTATIONS[name]
    p = mutate(copy.deepcopy(_good()))
    errs = nr.validate_passage(p, p["year"], "t")
    assert any(needle in e for e in errs), f"{name}: expected a problem mentioning {needle!r}, got {errs}"


def test_help_examples_leave_the_session_rng_where_it_was():
    """Pressing Help must not change what the child is asked next, or the answer order."""
    fn = {"x": ni.NAPLAN_ITEM_SOURCES["naplan_y5_reading"]["nap5r_find_info"]}
    plain, helped = ItemGenerator(fn, rng=random.Random(4)), ItemGenerator(fn, rng=random.Random(4))
    for _ in range(12):
        a, b = plain.sample("x"), helped.sample("x")
        assert (a.stem, a.choices) == (b.stem, b.choices)
        examples = {helped.example("x").stem for _ in range(8)}
        assert len(examples) > 1, "retries must be able to find a different question"


def test_a_passage_file_that_is_not_yaml_names_the_file(tmp_path, monkeypatch):
    (tmp_path / "y3").mkdir()
    (tmp_path / "y3" / "broken.yaml").write_text("questions: [unclosed", encoding="utf-8")
    monkeypatch.setattr(nr, "reading_dir", lambda: tmp_path)
    nr.load_passages.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="broken.yaml"):
            nr.load_passages(3)
    finally:
        nr.load_passages.cache_clear()


def test_a_missing_bank_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(nr, "reading_dir", lambda: tmp_path / "nowhere")
    nr.load_passages.cache_clear()
    try:
        assert any("0 passages" in e for e in nr.validate_bank(3))
    finally:
        nr.load_passages.cache_clear()


def _bank(tmp_path, monkeypatch, files: dict[str, str]):
    (tmp_path / "y3").mkdir()
    for name, text in files.items():
        (tmp_path / "y3" / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(nr, "reading_dir", lambda: tmp_path)
    nr.load_passages.cache_clear()


@pytest.fixture
def _fresh_cache():
    yield
    nr.load_passages.cache_clear()


@pytest.mark.parametrize("text", ["- just\n- a list\n", "", "42\n"])
def test_a_passage_file_that_is_not_a_mapping_is_named(tmp_path, monkeypatch, _fresh_cache, text):
    """It was skipped silently, so the report never said which file was wrong."""
    _bank(tmp_path, monkeypatch, {"odd.yaml": text})
    assert any("odd.yaml" in e for e in nr.validate_bank(3)), nr.validate_bank(3)
    assert any("odd.yaml" in e for e in nr.runtime_problems(3))


MALFORMED = {
    "a question that is a string": "questions: [just text, {id: q1, skill: find_info}]",
    "questions is a number": "questions: 5",
    "questions is a string": "questions: hello",
    "body is a number": "body: 7\nquestions: [{id: q1, skill: find_info}]",
    "question id is a list": "questions: [{id: [1], skill: find_info}, {id: [1], skill: find_info}]",
    "passage id is a list": "id: [1]\nquestions: []",
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_malformed_passages_are_reported_not_crashed_on(tmp_path, monkeypatch, _fresh_cache, capsys, name):
    """validate_bank, runtime_problems, questions_for and the author's report script all
    did q.get / len / count_words on whatever YAML produced, and crashed with a traceback."""
    import importlib.util
    _bank(tmp_path, monkeypatch, {"bad.yaml": MALFORMED[name]})
    assert any("bad.yaml" in e for e in nr.validate_bank(3))
    assert nr.runtime_problems(3)
    nr.questions_for(3, "find_info")
    spec = importlib.util.spec_from_file_location("check_naplan_reading",
                                                  REPO / "scripts" / "check_naplan_reading.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["3"]) == 1
    assert "PROBLEM: y3/bad.yaml" in capsys.readouterr().out


def test_a_passage_dated_today_in_australia_passes_on_a_utc_machine():
    """date.today() on a UTC runner is a day behind Australia for most of the day."""
    from datetime import date, timedelta
    p = _good()
    p["created"] = (date.today() + timedelta(days=1)).isoformat()
    assert not any("future" in e for e in _errs(p))


def test_startup_checks_structure_not_the_authoring_rules(tmp_path, monkeypatch, _fresh_cache):
    """The app runs runtime_problems before serving a reading pack. A rule that depends on
    the machine's clock (or on word counts and style) must not stop a family's app."""
    import yaml
    shipped = {p["_source"].split("/")[1]: {k: v for k, v in p.items() if k != "_source"}
               for p in nr.load_passages(3)}
    for data in shipped.values():
        data["created"] = "2999-01-01"
    _bank(tmp_path, monkeypatch, {n: yaml.safe_dump(d, allow_unicode=True) for n, d in shipped.items()})
    assert any("future" in e for e in nr.validate_bank(3))
    assert nr.runtime_problems(3) == []


@pytest.mark.parametrize("year", YEARS)
def test_the_shipped_bank_passes_the_startup_check(year):
    assert nr.runtime_problems(year) == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
