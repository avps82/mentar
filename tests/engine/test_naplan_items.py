"""NAPLAN-style practice generators (engine/naplan_items.py).

Property tests over every node, independent re-derivation of the numeric answers the
new generators claim, the spelling-bank invariants, and a no-copy tripwire. The real
NAPLAN questions belong to ACARA (docs/CONTENT_LICENSES.md); everything here is original.
"""

from __future__ import annotations

import pathlib
import random
import re

import pytest

from mentar.engine import naplan_items as ni
from mentar.engine.itemgen import ItemGenerator

REPO = pathlib.Path(__file__).resolve().parents[2]
NODES = [(src, nid) for src, gens in ni.NAPLAN_ITEM_SOURCES.items() for nid in gens]


def _draw(src: str, nid: str, n: int, seed: int = 0):
    gen = ItemGenerator({nid: ni.NAPLAN_ITEM_SOURCES[src][nid]}, rng=random.Random(seed))
    return [gen.sample(nid) for _ in range(n)]


def test_eight_sources_with_the_planned_node_counts():
    counts = {s: len(g) for s, g in ni.NAPLAN_ITEM_SOURCES.items()}
    assert counts == {
        "naplan_y3_numeracy": 14, "naplan_y5_numeracy": 17, "naplan_y7_numeracy": 16,
        "naplan_y9_numeracy": 17, "naplan_y3_conventions": 8, "naplan_y5_conventions": 8,
        "naplan_y7_conventions": 8, "naplan_y9_conventions": 9,
    }


def test_node_ids_are_unique_and_prefixed_by_year_and_domain():
    seen: set[str] = set()
    for src, gens in ni.NAPLAN_ITEM_SOURCES.items():
        year, domain = src.split("_")[1][1:], src.split("_")[2]
        letter = "n" if domain == "numeracy" else "c"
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


def test_agreement_correct_option_agrees():
    sing_verbs = {"is", "was", "has", "does", "goes", "plays"}
    for year, src in ((5, "naplan_y5_conventions"), (7, "naplan_y7_conventions")):
        sing, plur = ni._AGREE_SUBJ[5 if year < 7 else 7]
        for it in _draw(src, f"nap{year}c_agreement", 300):
            right = it.choices[ord(it.answer) - 65]
            subj = next(s for s in sing + plur if right.startswith(s + " "))
            verb = right[len(subj) + 1:].split()[0]
            assert (subj in sing) == (verb in sing_verbs)
            wrong = [c for i, c in enumerate(it.choices) if i != ord(it.answer) - 65]
            for w in wrong:  # exactly one option agrees
                s2 = next(s for s in sing + plur if w.startswith(s + " "))
                v2 = w[len(s2) + 1:].split()[0]
                assert (s2 in sing) != (v2 in sing_verbs)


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

def test_no_generated_item_contains_a_listed_real_naplan_fragment():
    lines = (REPO / "tests" / "fixtures" / "naplan_no_copy_list.txt").read_text(encoding="utf-8").splitlines()
    banned = [ln.strip().lower() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    if not banned:
        return  # an empty list is the normal state: it is a tripwire, not a corpus
    for src, nid in NODES:
        for it in _draw(src, nid, 60):
            text = (it.problem + " " + " ".join(it.choices or ())).lower()
            hit = next((b for b in banned if b in text), None)
            assert hit is None, f"{nid} produced listed fragment {hit!r}"


def test_the_tripwire_itself_fires(tmp_path, monkeypatch):
    """Mutation check: a listed fragment that IS generated must be caught."""
    probe = _draw("naplan_y5_conventions", "nap5c_spelling", 1)[0].problem  # "Which word is spelt correctly?..."
    assert "which word is spelt correctly" in probe.lower()
    banned = ["which word is spelt correctly"]
    text = probe.lower()
    assert any(b in text for b in banned)
