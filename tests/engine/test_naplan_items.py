"""NAPLAN-style practice generators (engine/naplan_items.py).

Property tests over every node, independent re-derivation of the numeric answers the
new generators claim, the spelling-bank invariants, and a no-copy tripwire. The real
NAPLAN questions belong to ACARA (docs/CONTENT_LICENSES.md); everything here is original.
"""

from __future__ import annotations

import collections
import pathlib
import random
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "src"))

from mentar.engine import naplan_items as ni
from mentar.engine.itemgen import ItemGenerator

REPO = pathlib.Path(__file__).resolve().parents[2]
NODES = [(src, nid) for src, gens in ni.NAPLAN_ITEM_SOURCES.items() for nid in gens]


def _draw(src: str, nid: str, n: int, seed: int = 0):
    gen = ItemGenerator({nid: ni.NAPLAN_ITEM_SOURCES[src][nid]}, rng=random.Random(seed))
    return [gen.sample(nid) for _ in range(n)]


def test_twelve_sources_with_the_planned_node_counts():
    counts = {s: len(g) for s, g in ni.NAPLAN_ITEM_SOURCES.items()}
    assert counts == {
        "naplan_y3_numeracy": 18, "naplan_y5_numeracy": 19, "naplan_y7_numeracy": 18,
        "naplan_y9_numeracy": 22, "naplan_y3_conventions": 8, "naplan_y5_conventions": 8,
        "naplan_y7_conventions": 8, "naplan_y9_conventions": 11,
        "naplan_y3_reading": 6, "naplan_y5_reading": 7, "naplan_y7_reading": 8, "naplan_y9_reading": 9,
    }


def test_node_ids_are_unique_and_prefixed_by_year_and_domain():
    seen: set[str] = set()
    for src, gens in ni.NAPLAN_ITEM_SOURCES.items():
        year, domain = src.split("_")[1][1:], src.split("_")[2]
        letter = {"numeracy": "n", "conventions": "c", "reading": "r"}[domain]
        for nid in gens:
            assert nid.startswith(f"nap{year}{letter}_"), nid
            assert nid not in seen, f"duplicate node id {nid}"
            seen.add(nid)


@pytest.mark.parametrize("src,nid", NODES)
def test_every_node_draws_well_formed_items(src, nid):
    for it in _draw(src, nid, 120):
        assert it.problem.strip() and it.answer.strip()
        if it.answer_type == "mc4":
            assert it.choices and len(it.choices) == 4 and len(set(it.choices)) == 4
            assert it.answer in "ABCD"


@pytest.mark.parametrize("src,nid", NODES)
def test_same_seed_gives_the_same_items(src, nid):
    a = [(i.problem, i.answer) for i in _draw(src, nid, 10, seed=5)]
    b = [(i.problem, i.answer) for i in _draw(src, nid, 10, seed=5)]
    assert a == b


# ── independent re-derivation of the new numeric generators ─────────────────────────

def _minutes(clock: str) -> int:
    m = re.fullmatch(r"(\d+):(\d+) (am|pm)", clock)
    h, mi, ap = int(m[1]), int(m[2]), m[3]
    return (h % 12 + (12 if ap == "pm" else 0)) * 60 + mi


def test_elapsed_time_answer_matches_the_two_clock_times():
    for it in _draw("naplan_y3_numeracy", "nap3n_elapsed_time", 200):
        t = re.findall(r"\d+:\d+ [ap]m", it.problem)
        assert len(t) == 2 and int(it.answer) == _minutes(t[1]) - _minutes(t[0]) > 0


def test_metric_conversion_answers_are_correct():
    f = {("m", "cm"): 100, ("kg", "g"): 1000, ("cm", "mm"): 10, ("km", "m"): 1000, ("L", "mL"): 1000}
    for year, src in ((5, "naplan_y5_numeracy"), (7, "naplan_y7_numeracy")):
        for it in _draw(src, f"nap{year}n_unit_convert", 300):
            m = re.fullmatch(r"How many (\w+) are in (\d+) (\w+)\?", it.problem)
            if m:
                to, n, frm = m[1], int(m[2]), m[3]
                factor = f.get((frm, to)) or f.get((to, frm))
                assert factor
                want = n * factor if (frm, to) in f else n // factor
                assert int(it.answer) == want
            else:  # km + m two-step (Year 7 only)
                km, mm = map(int, re.findall(r"(\d+) km (\d+) m", it.problem)[0])
                assert year == 7 and int(it.answer) == km * 1000 + mm


def test_column_graph_answers_are_correct():
    for year, src in ((3, "naplan_y3_numeracy"), (5, "naplan_y5_numeracy")):
        for it in _draw(src, f"nap{year}n_column_graph", 300):
            vals = dict((k, int(v)) for k, v in re.findall(r"(\w+) (\d+)(?:,|\.)", it.problem.split("is: ")[1]))
            diff = re.search(r"did (\w+) have than (\w+)\?|on (\w+) than on (\w+)\?", it.problem)
            if "more" in it.problem:
                a, b = [g for g in diff.groups() if g]
                assert int(it.answer) == vals[a] - vals[b] > 0
            else:
                a, b = re.search(r"did (\w+) and (\w+) have altogether", it.problem).groups()
                assert int(it.answer) == vals[a] + vals[b]


def test_ratio_share_answers_are_correct():
    for it in _draw("naplan_y7_numeracy", "nap7n_ratio", 200) + _draw("naplan_y9_numeracy", "nap9n_ratio", 300):
        if "ratio" in it.problem:
            total = int(re.search(r"share \$(\d+) in the ratio ([\d:]+)", it.problem)[1])
            parts = [int(p) for p in re.search(r"ratio ([\d:]+)\.", it.problem)[1].split(":")]
            who = re.search(r"does (\w+) receive", it.problem)[1]
            names = re.match(r"(.+) and (\w+) share", it.problem)
            order = [n.strip() for n in names[1].split(",")] + [names[2]]
            assert total % sum(parts) == 0
            assert int(it.answer) == total // sum(parts) * parts[order.index(who)]
        else:  # Year 9 rate problem
            km, hrs, more = map(int, re.search(r"rides (\d+) km in (\d+) hours.*in (\d+) hours", it.problem).groups())
            assert int(it.answer) == km // hrs * more


def test_index_laws_correct_option_is_the_right_power():
    for it in _draw("naplan_y9_numeracy", "nap9n_index_laws", 300):
        a, b = map(int, re.findall(r"\^(\d+)", it.problem.split("(x^n")[0])[:2])
        stem = it.problem.split(" (x^n")[0]
        want = a + b if "×" in stem else (a - b if "÷" in stem else a * b)
        assert it.choices[ord(it.answer) - 65] == f"x^{want}"


def test_sentence_punctuation_correct_option_is_correct():
    for it in _draw("naplan_y3_conventions", "nap3c_sentence_punct", 200):
        right = it.choices[ord(it.answer) - 65]
        assert right[0].isupper() and right[-1] in ".?!"
        wh = right.split()[0].lower()
        assert (right[-1] == "?") == (wh in {"what", "where", "how", "can"} and "what a" not in right.lower())


def _acceptable_punctuation(option: str) -> bool:
    """Is `option` a correctly punctuated version of one of the bank sentences?

    A statement or command may end with a full stop OR an exclamation mark ("I won the
    race." is as correct as "I won the race!"), so both count; a question needs "?".
    """
    for words, mark in ni._SENT:
        if option[:-1] == words[0].upper() + words[1:]:
            return option[-1] in ({"?"} if mark == "?" else {".", "!"})
    return False


def test_sentence_punctuation_has_exactly_one_acceptable_option():
    """Mutation-minded: the generator once offered "I won the race." as WRONG next to
    "I won the race!" -- two correct options in half the draws."""
    for it in _draw("naplan_y3_conventions", "nap3c_sentence_punct", 400):
        right = it.choices[ord(it.answer) - 65]
        assert _acceptable_punctuation(right), right
        assert sum(_acceptable_punctuation(c) for c in it.choices) == 1, it.choices


def test_sentence_punctuation_stem_names_its_sentence():
    """The no-repeat window keys mc4 items on the STEM (itemgen._dedup_key). A stem that
    never changes made every draw look like a repeat, so the same sentence came back
    within a 10-question session more often than not."""
    stems = {it.stem for it in _draw("naplan_y3_conventions", "nap3c_sentence_punct", 600)}
    assert len(stems) == len(ni._SENT)
    for it in _draw("naplan_y3_conventions", "nap3c_sentence_punct", 100):
        assert it.choices[ord(it.answer) - 65] not in it.stem, "the stem must not show the answer"


def test_present_tense_question_never_offers_a_present_continuous_sentence():
    """"Mia is playing" IS a present tense (present continuous), so it cannot be a
    wrong answer to "Which sentence is in the present tense?"."""
    for it in _draw("naplan_y5_conventions", "nap5c_verb_tense", 600):
        if "the present tense" in it.stem:  # unqualified: "simple present" is fine
            assert not any(re.search(r" (is|are) \w+ing\b", c) for c in it.choices), it.problem


# Each of these is a real English word or a dictionary-listed informal spelling, so it
# cannot be offered as the "wrong" spelling (friand: an almond cake sold in every
# Australian cafe; materiel: military supplies; calender: a pressing machine).
_REAL_OR_INFORMAL = {"friand", "materiel", "calender", "thru", "yer", "enuf", "enuff", "embarras"}


def test_no_listed_misspelling_is_a_real_or_informal_word():
    for year, bank in ni._SPELL.items():
        for word, wrong in bank.items():
            assert not (set(wrong) & _REAL_OR_INFORMAL), f"Year {year} {word}: {set(wrong) & _REAL_OR_INFORMAL}"


def test_ratios_are_written_in_simplest_form():
    from functools import reduce
    from math import gcd
    for src, nid in (("naplan_y7_numeracy", "nap7n_ratio"), ("naplan_y9_numeracy", "nap9n_ratio")):
        for it in _draw(src, nid, 400):
            m = re.search(r"ratio ([\d:]+)\.", it.problem)
            if m:
                parts = [int(p) for p in m[1].split(":")]
                assert reduce(gcd, parts) == 1, it.problem


def test_agreement_subjects_are_not_quantifier_phrases():
    """"A bunch of flowers were ..." is standard notional agreement (like "a lot of
    people are"), so a quantifier head would make a "wrong" option arguably right."""
    for year in (5, 7):
        for subj, *_ in ni._AGREE_FRAMES[year]:
            assert not re.match(r"(a|an) (bunch|lot|group|number|couple) of\b", subj.lower()), subj


@pytest.mark.parametrize("label,must_not", [
    ("Verb tense (past, present and future)", "NOMINALISATION"),
    ("Subject–verb agreement", "NOMINALISATION"),
])
def test_new_grammar_labels_do_not_route_to_the_nominalisation_picture(label, must_not):
    from mentar.engine.visual_scaffold import (
        _scan_scaffold_dir,
        first_diagram,
        load_visual_scaffold,
    )
    _scan_scaffold_dir.cache_clear()
    body = load_visual_scaffold(REPO / "curriculum" / "visual_scaffolds", "english", label)
    assert body and must_not not in (first_diagram(body) or ""), first_diagram(body)


def test_agreement_correct_option_agrees():
    sing_verbs = {"is", "was", "has", "does", "goes", "plays", "needs", "likes", "leaves"}  # independent of the data
    for year, src in ((5, "naplan_y5_conventions"), (7, "naplan_y7_conventions")):
        number = {subj: is_sing for subj, is_sing, _v, _r in ni._AGREE_FRAMES[year]}

        def split(sentence: str, number: dict[str, bool] = number) -> tuple[bool, str]:
            subj = max((s for s in number if sentence.startswith(s + " ")), key=len)
            return number[subj], sentence[len(subj) + 1:].split()[0]

        for it in _draw(src, f"nap{year}c_agreement", 300):
            for i, option in enumerate(it.choices):  # exactly one option agrees
                is_sing, verb = split(option)
                assert (is_sing == (verb in sing_verbs)) == (i == ord(it.answer) - 65), option


# ── spelling bank invariants ─────────────────────────────────────────────────────────

def test_spelling_bank_is_well_formed():
    for year, bank in ni._SPELL.items():
        assert len(bank) >= 30, f"Year {year} bank too small"
        all_words = set(bank)
        for word, wrong in bank.items():
            assert len(set(wrong)) == 3 and word not in wrong
            assert not (set(wrong) & all_words), f"{word}: a misspelling is another bank word"
            assert all(w == w.lower() and w.isalpha() for w in (word, *wrong))
            assert all(w != word for w in wrong)


def test_every_bank_word_has_a_sentence_with_one_blank():
    """A spelling question is a sentence with a gap, so each word needs one."""
    for year, bank in ni._SPELL.items():
        assert set(ni._PROOF[year]) == set(bank), f"Year {year}: words without a sentence: {set(bank) ^ set(ni._PROOF[year])}"


def test_proofread_sentences_use_bank_words_and_have_enough_distractors():
    for year, sents in ni._PROOF.items():
        for word, sent in sents.items():
            assert word in ni._SPELL[year] and sent.count("{w}") == 1
            toks = [t.strip(".,!?\"'") for t in sent.replace("{w}", "X").split() if t != "X"]
            assert len(set(t for t in toks if len(t) >= 2)) >= 3, sent
    for src, year in (("naplan_y3_conventions", 3), ("naplan_y5_conventions", 5),
                      ("naplan_y7_conventions", 7), ("naplan_y9_conventions", 9)):
        for it in _draw(src, f"nap{year}c_proofread", 200):
            bad = it.choices[ord(it.answer) - 65]
            assert bad in it.problem
            assert bad not in ni._SPELL[year], "answer must be the misspelling, not a real bank word"


def test_spelling_choice_marks_the_real_word_correct():
    for year, src in ((3, "naplan_y3_conventions"), (5, "naplan_y5_conventions"),
                      (7, "naplan_y7_conventions"), (9, "naplan_y9_conventions")):
        for it in _draw(src, f"nap{year}c_spelling", 200):
            assert it.choices[ord(it.answer) - 65] in ni._SPELL[year]
            assert sum(c in ni._SPELL[year] for c in it.choices) == 1


# ── originality tripwire ─────────────────────────────────────────────────────────────

def _first_listed_fragment_hit(banned: list[str], per_node: int = 60) -> str | None:
    """The scan the tripwire runs: the first (node, fragment) a generated item contains."""
    for src, nid in NODES:
        for it in _draw(src, nid, per_node):
            text = (it.problem + " " + " ".join(it.choices or ())).lower()
            hit = next((b for b in banned if b in text), None)
            if hit is not None:
                return f"{nid} produced listed fragment {hit!r}"
    return None


def test_no_generated_item_contains_a_listed_real_naplan_fragment():
    lines = (REPO / "tests" / "fixtures" / "naplan_no_copy_list.txt").read_text(encoding="utf-8").splitlines()
    banned = [ln.strip().lower() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    if not banned:
        return  # an empty list is the normal state: it is a tripwire, not a corpus
    hit = _first_listed_fragment_hit(banned)
    assert hit is None, hit


def test_the_tripwire_itself_fires():
    """Mutation check: the SAME scan the tripwire uses must catch a listed fragment that
    really is generated (the stem every spelling item carries), and stay quiet on one
    that is not."""
    assert _first_listed_fragment_hit(["for the gap"], per_node=5) is not None
    assert _first_listed_fragment_hit(["zz-not-a-real-fragment-zz"], per_node=5) is None


# ── the no-repeat window must actually work for spelling questions ─────────────────────

_SPELLING_NODES = [(f"naplan_y{y}_conventions", f"nap{y}c_{k}") for y in (3, 5, 7, 9)
                   for k in ("spelling", "proofread")]


@pytest.mark.parametrize("src,nid", _SPELLING_NODES)
def test_spelling_question_text_is_unique_per_word(src, nid):
    """The window keys mc4 items on their question text (itemgen._dedup_key). If two
    different words ever shared a question text the window would treat them as one."""
    year = int(src.split("_")[1][1:])
    stems: dict[str, str] = {}
    for it in _draw(src, nid, 600):
        stem = it.stem or it.problem
        answer = it.choices[ord(it.answer) - 65]
        assert stems.setdefault(stem, answer) == answer, f"one question text, two answers: {stem!r}"
    assert len(stems) == len(ni._SPELL[year]), "every word should come up and have its own text"


@pytest.mark.parametrize("src,nid", _SPELLING_NODES)
def test_no_word_repeats_inside_the_no_repeat_window(src, nid):
    """Mutation-minded: with the old fixed stem ("Which word is spelt correctly?") every draw
    looked new and a word repeated in about 80% of ten-question sessions."""
    gen = ItemGenerator({nid: ni.NAPLAN_ITEM_SOURCES[src][nid]}, rng=random.Random(4))
    seq = [(i.stem or i.problem) for i in (gen.sample(nid) for _ in range(400))]
    window = ItemGenerator._NO_REPEAT_WINDOW
    for k in range(len(seq) - window):
        assert seq[k + window] not in seq[k:k + window], f"repeat within {window} questions at draw {k + window}"


@pytest.mark.parametrize("src,nid", _SPELLING_NODES)
def test_a_ten_question_session_rarely_repeats_a_word(src, nid):
    repeats = 0
    for seed in range(300):
        gen = ItemGenerator({nid: ni.NAPLAN_ITEM_SOURCES[src][nid]}, rng=random.Random(seed))
        stems = [(i.stem or i.problem) for i in (gen.sample(nid) for _ in range(10))]
        repeats += len(set(stems)) < 10
    assert repeats / 300 < 0.15, f"{repeats}/300 sessions repeated a question"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


# ── level fixes from the curriculum check (2026-12-30) ────────────────────────────────

def test_wrong_year_skills_are_gone_from_the_packs():
    ids = {n for g in ni.NAPLAN_ITEM_SOURCES.values() for n in g}
    for gone in ("nap5n_negative", "nap5n_mean", "nap5n_fraction_whole",
                 "nap7n_percent_change", "nap7c_active_passive"):
        assert gone not in ids, gone
    assert "nap9c_active_passive" in ids


def test_every_stretch_node_exists_and_each_year_has_enough_for_the_hard_sets():
    ids = {n for g in ni.NAPLAN_ITEM_SOURCES.values() for n in g}
    assert ni.STRETCH_NODES <= ids
    for year in (3, 5, 7, 9):
        assert sum(n.startswith(f"nap{year}n_") for n in ni.STRETCH_NODES) >= 3, year


def test_year_3_march_sums_need_no_carrying_past_two_digits():
    for nid in ("nap3n_addition", "nap3n_subtraction"):
        for it in _draw("naplan_y3_numeracy", nid, 400):
            a, op, b = re.fullmatch(r"What is (\d+) ([+−]) (\d+)\?", it.problem).groups()
            if len(a) == 3:
                for x, y in zip(a, b.zfill(3), strict=True):
                    assert (int(x) + int(y) <= 9) if op == "+" else (int(x) >= int(y)), it.problem
            assert int(it.answer) == (int(a) + int(b) if op == "+" else int(a) - int(b))


def test_the_new_numeracy_answers_are_correct():
    for it in _draw("naplan_y5_numeracy", "nap5n_fraction_of_amount", 200):
        total, d = map(int, re.search(r"has (\d+) .* away 1/(\d+)", it.problem).groups())
        assert total % d == 0 and int(it.answer) == total // d
    for it in _draw("naplan_y5_numeracy", "nap5n_mode", 200):
        values = [int(v) for v in re.search(r"was ([\d, ]+)\. Which", it.problem)[1].split(", ")]
        assert values.count(int(it.answer)) == 3 and all(values.count(v) == 1 for v in values if v != int(it.answer))
    for it in _draw("naplan_y7_numeracy", "nap7n_discount", 200):
        price, pct = map(int, re.search(r"costs \$(\d+).*for (\d+)% off", it.problem).groups())
        assert int(it.answer) * 100 == price * pct


def test_best_buy_is_not_always_pack_a():
    seen = collections.Counter(i.answer for i in _draw("naplan_y7_numeracy", "nap7n_best_buy", 200))
    assert seen["A"] > 60 and seen["B"] > 60, seen
    for it in _draw("naplan_y7_numeracy", "nap7n_best_buy", 100):
        (an, ac), (bn, bc) = [(int(n), int(c)) for n, c in re.findall(r"(\d+) bars for \$(\d+)", it.problem)]
        assert it.answer == ("A" if ac / an < bc / bn else "B")


def test_apostrophe_options_do_not_announce_the_answer():
    for it in _draw("naplan_y7_conventions", "nap7c_apostrophes", 100):
        assert not any("apostrophe" in c.lower() or "correct" in c.lower() for c in it.choices)


def test_negative_multiplication_always_has_a_negative_and_fractions_never_land_on_a_whole():
    for it in _draw("naplan_y9_numeracy", "nap9n_neg_mult", 300):
        assert "-" in it.problem or "−" in it.problem, it.problem
    for it in _draw("naplan_y7_numeracy", "nap7n_fractions", 300):
        assert not it.answer.endswith("/1"), it.problem


# ── review fixes (2026-12-30) ────────────────────────────────────────────────────────

# Listed "misspellings" that a dictionary accepts as a word or a variant spelling: nite and
# altho (informal), agen (dialect), whare (Maori, in NZ and Australian dictionaries), stoped
# (past tense of the mining verb stope), stopt (archaic), florescent (flowering), haras (a stud
# farm), anser (the goose genus), belive/chuse/develope/countrey/mistery (archaic forms),
# hurd (hurds, flax fibre), sed/skool/thort/muther (eye dialect), hoppin (hopping, dropped g).
_ALSO_REAL = {"nite", "altho", "agen", "whare", "stoped", "stopt", "florescent", "haras", "anser",
              "belive", "chuse", "develope", "countrey", "mistery", "hurd", "sed", "skool", "thort",
              "muther", "hoppin"}
_RUDE = ("cunt", "fuck", "shit", "piss", "cock", "dick", "slut", "wank", "twat", "arse")


def test_no_misspelling_is_a_dictionary_word_or_rude():
    for year, bank in ni._SPELL.items():
        for word, wrong in bank.items():
            assert not set(wrong) & _ALSO_REAL, f"Year {year} {word}: {set(wrong) & _ALSO_REAL}"
            for w in wrong:
                assert not any(r in w for r in _RUDE), f"Year {year} {word}: {w}"


def test_an_apostrophe_error_cannot_also_be_read_as_a_contraction():
    """"Fresh apple's for sale." reads as "Fresh apple is for sale", a contraction: two right
    answers when the question asks for one. A plural error must sit after a counting word."""
    errors = set()
    for it in _draw("naplan_y7_conventions", "nap7c_apostrophes", 400):
        if "ERROR" in it.stem:
            errors.add(it.choices["ABCD".index(it.answer)])
    assert errors
    for e in errors:
        for m in re.finditer(r"(\w+)'s\b", e):
            before = e[: m.start()].split()
            assert before and before[-1].lower() in {"two", "three", "four", "five", "some", "many"}, e


def test_comparing_words_have_one_fitting_word():
    for sentence, right, wrong in ni._COMPARING:
        if right.endswith("est"):  # "Sam is the tall child" is good English: force the superlative
            assert "of all" in sentence.lower() or " ever " in sentence, sentence
        for w in wrong:  # "most funny" and "more heavy" are heard and printed: not safely wrong
            if w.startswith(("more ", "most ")):
                adj = w.split()[1]
                assert adj.endswith(("er", "est")) or adj in {"tall", "big", "cold", "fast", "long", "hot"}, w


@pytest.mark.parametrize("nid,src", [("nap7c_punctuation_marks", "naplan_y7_conventions"),
                                     ("nap9c_punctuation_marks", "naplan_y9_conventions")])
def test_each_punctuation_row_is_its_own_question(nid, src):
    """The no-repeat window keys an mc4 item on its stem: one fixed stem made every row look
    like the same question, so the window could never stop a repeat."""
    stems = {it.stem for it in _draw(src, nid, 300)}
    assert len(stems) == 6, stems


def test_the_bigger_pack_is_not_always_the_better_buy():
    bigger_wins = collections.Counter()
    for it in _draw("naplan_y7_numeracy", "nap7n_best_buy", 300):
        (an, _), (bn, _) = [(int(n), int(c)) for n, c in re.findall(r"(\d+) bars for \$(\d+)", it.problem)]
        bigger_wins[(an > bn) == (it.answer == "A")] += 1
    assert bigger_wins[True] > 60 and bigger_wins[False] > 60, bigger_wins


def test_an_option_ending_in_a_full_stop_gets_no_second_one():
    from mentar.engine.itemgen import compose_mc_problem
    assert compose_mc_problem("Q?", ["a", "b", "c", "It rained."]).endswith("D) It rained. Answer with the letter.")
    assert compose_mc_problem("Q?", ["a", "b", "c", "Did it?"]).endswith("D) Did it? Answer with the letter.")
    assert compose_mc_problem("Q?", ["a", "b", "c", "“Go.”"]).endswith("D) “Go.” Answer with the letter.")
    assert compose_mc_problem("Q?", ["a", "b", "c", "4"]).endswith("D) 4. Answer with the letter.")


def test_one_red_marble_is_singular():
    for it in _draw("naplan_y7_numeracy", "nap7n_probability", 200):
        assert "1 of them are" not in it.problem, it.problem


def test_the_harder_and_missing_variants_have_correct_answers():
    for it in _draw("naplan_y9_numeracy", "nap9n_equations_both", 200):
        a, b, c, d = map(int, re.search(r"If (\d+)x \+ (\d+) = (\d+)x \+ (-?\d+)", it.problem).groups())
        assert a * int(it.answer) + b == c * int(it.answer) + d
    for it in _draw("naplan_y9_numeracy", "nap9n_mean_score", 200):
        scores = [int(v) for v in re.search(r"scores are ([\d, ]+)\.", it.problem)[1].split(", ")]
        target = int(re.search(r"to be (\d+)", it.problem)[1])
        assert (sum(scores) + int(it.answer)) == target * (len(scores) + 1) and int(it.answer) > 0
    for it in _draw("naplan_y9_numeracy", "nap9n_triangle_prism", 200):
        length, base, height = map(int, re.search(r"is (\d+) cm long.*base (\d+) cm and height (\d+)", it.problem).groups())
        assert int(it.answer) * 2 == base * height * length
    for it in _draw("naplan_y9_numeracy", "nap9n_index_numeric", 200):
        m = re.search(r"(\d+)\^(\d+) ([×÷]) \d+\^(\d+) = ", it.problem)
        a, op, b = int(m[2]), m[3], int(m[4])
        assert int(it.answer) == (a + b if op == "×" else a - b)
    for it in _draw("naplan_y7_numeracy", "nap7n_equations_times", 200):
        x = int(it.answer)
        if "×" in it.problem:
            k, total = map(int, re.search(r"If (\d+) × x = (\d+)", it.problem).groups())
            assert k * x == total
        else:
            k, q = map(int, re.search(r"x ÷ (\d+) = (\d+)", it.problem).groups())
            assert x == k * q
    for it in _draw("naplan_y5_numeracy", "nap5n_hundredths", 200):
        a, b = map(float, re.findall(r"\d+\.\d\d", it.problem))
        assert abs(float(it.answer) - (a + b)) < 1e-9
    for it in _draw("naplan_y5_numeracy", "nap5n_chance", 200):
        red, blue = map(int, re.search(r"holds (\d+) red and (\d+) blue", it.problem).groups())
        assert it.choices[ord(it.answer) - 65] == f"{red}/{red + blue}"
    for it in _draw("naplan_y3_numeracy", "nap3n_unit_fractions", 200):
        parts = re.search(r"into (\d+) equal", it.problem)
        assert not parts or int(parts[1]) in (2, 3, 4, 5, 8, 10), it.problem


def test_chance_options_are_four_different_fractions_not_just_four_strings():
    """4/6 beside 2/3 is one wrong answer twice: a child crosses out both and guesses from two."""
    from fractions import Fraction
    for it in _draw("naplan_y5_numeracy", "nap5n_chance", 600):
        values = {Fraction(*map(int, c.split("/"))) for c in it.choices}
        assert len(values) == 4, it.choices
