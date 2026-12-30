#!/usr/bin/env python3
"""Regenerate curriculum/templates/AU_NAPLAN/*.md from the node specs below.

Dev tool, not shipped. The templates are data files, but each node's
`transfer_seeds[0]` must be a REAL draw from its generator
(tests/engine/test_seeds_match_their_generator.py), so it is drawn here with
`random.Random(0)` rather than typed by hand. Re-run after changing a generator's
fact table or a node label:

    .venv/bin/python scripts/build_naplan_templates.py

Every label and question is Mentar-authored; NAPLAN is named only to say what the
practice is in the style of (docs/CONTENT_LICENSES.md, "NAPLAN practice").
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mentar.engine.itemgen import ItemGenerator  # noqa: E402
from mentar.engine.naplan_items import NAPLAN_ITEM_SOURCES  # noqa: E402
from mentar.engine.naplan_reading import SKILLS_BY_YEAR  # noqa: E402

OUT = ROOT / "curriculum" / "templates" / "AU_NAPLAN"
STAMP = "2026-12-29T00:00:00Z"

# (node id, label, strand)
NUMERACY = {
    3: [
        ("nap3n_place_value", "Place value to 999", "Number"),
        ("nap3n_addition", "Adding numbers to 1000", "Number"),
        ("nap3n_subtraction", "Subtracting numbers to 1000", "Number"),
        ("nap3n_mult_facts", "Times tables: 3, 4, 5 and 10", "Number"),
        ("nap3n_division", "Sharing and grouping (division)", "Number"),
        ("nap3n_unit_fractions", "Unit fractions", "Number"),
        ("nap3n_money", "Giving change", "Number"),
        ("nap3n_pattern", "Number patterns", "Algebra"),
        ("nap3n_elapsed_time", "Elapsed time (how long did it take)", "Measurement"),
        ("nap3n_perimeter", "Perimeter — walk around", "Measurement"),
        ("nap3n_shapes_3d", "3D shapes", "Space"),
        ("nap3n_picture_graph", "Picture graphs", "Statistics"),
        ("nap3n_column_graph", "Reading a column graph", "Statistics"),
        ("nap3n_add_regroup", "Adding three-digit numbers with carrying", "Number"),
        ("nap3n_sub_regroup", "Subtracting three-digit numbers with borrowing", "Number"),
        ("nap3n_chance", "Chance words", "Probability"),
        ("nap3n_time_oclock", "Reading o'clock time", "Measurement"),
        ("nap3n_length_compare", "Comparing lengths", "Measurement"),
    ],
    5: [
        ("nap5n_decimal_place_value", "Decimal place value (tenths)", "Number"),
        ("nap5n_add_sub_decimals", "Adding and subtracting decimals", "Number"),
        ("nap5n_mult_facts", "Times tables to 10 × 10", "Number"),
        ("nap5n_division_whole", "Sharing equally (division)", "Number"),
        ("nap5n_hundredths", "Adding decimals with hundredths", "Number"),
        ("nap5n_chance", "Probability as a fraction", "Probability"),
        ("nap5n_division_remainder", "Division with a remainder, as a mixed number", "Number"),
        ("nap5n_equiv_fractions", "Equivalent fractions", "Number"),
        ("nap5n_fraction_of_amount", "Unit fractions of a collection", "Number"),
        ("nap5n_percent", "Percentages of a quantity (10%, 25%, 50%, 75%)", "Number"),
        ("nap5n_sequence", "Sequence rules", "Algebra"),
        ("nap5n_perimeter", "Perimeter of a rectangle", "Measurement"),
        ("nap5n_area_squares", "Area by counting squares", "Measurement"),
        ("nap5n_unit_convert", "Converting metric units (mm, cm, m, g, kg)", "Measurement"),
        ("nap5n_24h_time", "24-hour time", "Measurement"),
        ("nap5n_angles", "Angles in degrees", "Space"),
        ("nap5n_grid", "Moving on a grid", "Space"),
        ("nap5n_column_graph", "Reading a column graph", "Statistics"),
        ("nap5n_mode", "Finding the most common value", "Statistics"),
    ],
    7: [
        ("nap7n_integers", "Adding and subtracting integers", "Number"),
        ("nap7n_order_ops", "Order of operations with negative numbers", "Number"),
        ("nap7n_fractions", "Adding fractions with different denominators", "Number"),
        ("nap7n_mult_decimals", "Multiplying decimals", "Number"),
        ("nap7n_frac_dec", "Fraction and decimal equivalence", "Number"),
        ("nap7n_discount", "Percentage discounts", "Number"),
        ("nap7n_best_buy", "Best buy (unit price)", "Number"),
        ("nap7n_ratio", "Ratios and rates", "Number"),
        ("nap7n_equations", "Solving one-step equations", "Algebra"),
        ("nap7n_equations_times", "Solving equations with multiplication and division", "Algebra"),
        ("nap7n_area_rectangle", "Area of a rectangle", "Measurement"),
        ("nap7n_area_triangle", "Area of a triangle", "Measurement"),
        ("nap7n_volume", "Volume of a rectangular prism", "Measurement"),
        ("nap7n_unit_convert", "Converting metric units (including km and L)", "Measurement"),
        ("nap7n_angles", "Angles on a straight line", "Space"),
        ("nap7n_quadrant", "Cartesian quadrants", "Space"),
        ("nap7n_median", "Finding the median", "Statistics"),
        ("nap7n_probability", "Probability as a decimal", "Probability"),
    ],
    9: [
        ("nap9n_expressions", "Writing algebraic expressions from words", "Algebra"),
        ("nap9n_combine", "Combining algebraic expressions", "Algebra"),
        ("nap9n_two_step", "Solving two-step equations", "Algebra"),
        ("nap9n_index_numeric", "Index laws with number bases", "Number"),
        ("nap9n_equations_both", "Equations with x on both sides", "Algebra"),
        ("nap9n_mean_score", "The score needed to reach a mean", "Statistics"),
        ("nap9n_triangle_prism", "Volume of a triangular prism", "Measurement"),
        ("nap9n_map_scale", "Map scales and ratios", "Space"),
        ("nap9n_index_laws", "Index laws (multiplying, dividing and raising powers)", "Algebra"),
        ("nap9n_neg_mult", "Multiplying negative numbers", "Number"),
        ("nap9n_squares", "Square numbers and square roots", "Number"),
        ("nap9n_div_decimals", "Dividing decimals", "Number"),
        ("nap9n_percent_change", "Percentage increase and decrease", "Number"),
        ("nap9n_simple_interest", "Simple interest", "Finance"),
        ("nap9n_ratio", "Ratios and rates", "Number"),
        ("nap9n_speed", "Speed and time problems", "Measurement"),
        ("nap9n_pythagoras", "Pythagoras' theorem (hypotenuse)", "Measurement"),
        ("nap9n_volume", "Volume of a rectangular prism", "Measurement"),
        ("nap9n_scale_factor", "Similar shapes and scale factor", "Space"),
        ("nap9n_scatter", "Reading a scatterplot trend", "Statistics"),
        ("nap9n_range", "Range of a data set", "Statistics"),
        ("nap9n_two_stage", "Two-stage probability", "Probability"),
    ],
}

CONVENTIONS = {
    3: [
        ("nap3c_spelling", "Spelling — choose the correct spelling", "Spelling"),
        ("nap3c_proofread", "Proofreading — find the misspelt word", "Spelling"),
        ("nap3c_spelltype", "Spelling — type the misspelt word correctly", "Spelling"),
        ("nap3c_homophones", "Homophones (their/there, to/too)", "Grammar and punctuation"),
        ("nap3c_sentence_punct", "Punctuation — capital letters, full stops and question marks", "Grammar and punctuation"),
        ("nap3c_speech_marks", "Speech marks", "Grammar and punctuation"),
        ("nap3c_contractions", "Contractions", "Grammar and punctuation"),
        ("nap3c_verb_tense", "Verb tense (past, present and future)", "Grammar and punctuation"),
        ("nap3c_comparatives", "Comparative and superlative adjectives", "Grammar and punctuation"),
    ],
    5: [
        ("nap5c_spelling", "Spelling — choose the correct spelling", "Spelling"),
        ("nap5c_proofread", "Proofreading — find the misspelt word", "Spelling"),
        ("nap5c_spelltype", "Spelling — type the misspelt word correctly", "Spelling"),
        ("nap5c_commas", "Commas", "Grammar and punctuation"),
        ("nap5c_proper_nouns", "Common and proper nouns", "Grammar and punctuation"),
        ("nap5c_word_classes", "Adverbs, pronouns and verbs", "Grammar and punctuation"),
        ("nap5c_conjunctions", "Conjunctions and prepositions", "Grammar and punctuation"),
        ("nap5c_verb_tense", "Verb tense (past, present and future)", "Grammar and punctuation"),
        ("nap5c_agreement", "Subject–verb agreement", "Grammar and punctuation"),
    ],
    7: [
        ("nap7c_spelling", "Spelling — choose the correct spelling", "Spelling"),
        ("nap7c_proofread", "Proofreading — find the misspelt word", "Spelling"),
        ("nap7c_spelltype", "Spelling — type the misspelt word correctly", "Spelling"),
        ("nap7c_apostrophes", "Apostrophes", "Grammar and punctuation"),
        ("nap7c_commas", "Commas", "Grammar and punctuation"),
        ("nap7c_punctuation_marks", "Commas, colons and brackets", "Grammar and punctuation"),
        ("nap7c_clauses", "Main and subordinate clauses", "Grammar and punctuation"),
        ("nap7c_formal", "Formal and informal language", "Grammar and punctuation"),
        ("nap7c_agreement", "Subject–verb agreement", "Grammar and punctuation"),
    ],
    9: [
        ("nap9c_spelling", "Spelling — choose the correct spelling", "Spelling"),
        ("nap9c_proofread", "Proofreading — find the misspelt word", "Spelling"),
        ("nap9c_spelltype", "Spelling — type the misspelt word correctly", "Spelling"),
        ("nap9c_sentence_types", "Simple, compound and complex sentences", "Grammar and punctuation"),
        ("nap9c_clauses", "Main and subordinate clauses", "Grammar and punctuation"),
        ("nap9c_adverbials", "Adverbial phrases", "Grammar and punctuation"),
        ("nap9c_nominalisation", "Nominalisation (verb or adjective to noun)", "Grammar and punctuation"),
        ("nap9c_modality", "High and low modality", "Grammar and punctuation"),
        ("nap9c_cohesion", "Cohesive devices", "Grammar and punctuation"),
        ("nap9c_apostrophes", "Apostrophes", "Grammar and punctuation"),
        ("nap9c_active_passive", "Active and passive voice", "Grammar and punctuation"),
        ("nap9c_punctuation_marks", "Semicolons, colons and dashes", "Grammar and punctuation"),
    ],
}

READING = {
    y: [(f"nap{y}r_{sk}", lab, "Reading") for sk, lab in (
        ("find_info", "Reading for meaning — finding facts in a text"),
        ("inference", "Reading for meaning — using clues to infer"),
        ("main_idea", "Main idea of a text"),
        ("vocab", "Word meaning in context"),
        ("purpose", "Author's purpose"),
        ("structure", "How texts are built"),
        ("language", "Figurative language in a text"),
        ("persuasive", "Persuasive and rhetorical devices in a text"),
        ("compare", "Comparing texts"),
    ) if sk in SKILLS_BY_YEAR[y]]
    for y in (3, 5, 7, 9)
}

DOMAINS = {
    "numeracy": dict(nodes=NUMERACY, subject="mathematics", icon="\U0001F9EE", name="Numeracy",
                     blurb="number, algebra, measurement, space, statistics and probability",
                     tags="mathematics"),
    "conventions": dict(nodes=CONVENTIONS, subject="english", icon="✏️", name="Conventions of language",
                        blurb="spelling, grammar and punctuation", tags="english"),
    "reading": dict(nodes=READING, subject="english", icon="\U0001F4D6", name="Reading",
                    blurb="reading a short text and answering questions about it", tags="english"),
}


def _seed(src: dict, node: str) -> tuple[str, str, str]:
    item = ItemGenerator({node: src[node]}, rng=random.Random(0)).sample(node)
    return item.problem, item.answer_type, item.checker


def build(year: int, domain: str) -> str:
    d = DOMAINS[domain]
    src = NAPLAN_ITEM_SOURCES[f"naplan_y{year}_{domain}"]
    nodes = d["nodes"][year]
    assert sorted(n[0] for n in nodes) == sorted(src), f"node ids and generators differ for {year}/{domain}"
    label = f"NAPLAN practice: {d['name']} — Year {year}"
    lines = [
        "---",
        "type: Mentar Curriculum Template",
        f'title: "{label} (AU)"',
        f'tags: [AU, NAPLAN, {d["tags"]}, "Year {year}"]',
        f'timestamp: "{STAMP}"',
        "# NAPLAN-style practice (Australia). Original, Mentar-authored items in the style of the",
        "# test: nothing is copied from ACARA's NAPLAN questions, papers or demonstration site",
        "# (ACARA owns those). Not official NAPLAN material; not endorsed by ACARA. Generated by",
        "# scripts/build_naplan_templates.py -- edit the specs there, not here.",
        "",
        f"template_id: naplan-y{year}-{domain}",
        "country: AU",
        f'year_level: "Year {year}"',
        f"subject: {d['subject']}",
        "section: naplan",
        f"naplan_domain: {domain}",
        'curriculum_standard: "Australian Curriculum v9 (topic alignment only)"',
        'schema_version: "0.1"',
        f'label: "{label}"',
        f'icon: "{d["icon"]}"',
        f'description: "Practice in the style of NAPLAN {d["name"].lower()} for Year {year}: {d["blurb"]}."',
        f"item_source: naplan_y{year}_{domain}",
        "",
        "language_register:",
        f'  reading_level: "~Year {year}"',
        '  vocabulary_note: "Plain test-style wording. One idea per question."',
        "",
        "concepts:",
    ]
    for nid, nlabel, strand in nodes:
        seed, atype, checker = _seed(src, nid)
        guess = 0.25 if atype == "mc4" else 0.05
        lines += [
            "",
            f"  - id: {nid}",
            f"    label: {json.dumps(nlabel, ensure_ascii=False)}",
            f"    strand: {json.dumps(strand)}",
            "    prereqs: []",
            "    grounding: {}",
            "    transfer_seeds:",
            f"      - {json.dumps(seed, ensure_ascii=False)}",
            "    verifier:",
            f"      answer_type: {atype}",
            f"      checker: {checker}",
            f"    bkt_priors: {{ guess: {guess}, slip: 0.1, learns: 0.2, forgets: 0 }}",
        ]
    lines += [
        "---",
        "",
        f"# NAPLAN practice: {d['name']}, Year {year}",
        "",
        f"Short, test-style practice questions on {d['blurb']}. Each node is its own skill, so",
        "progress here is tracked separately from the ordinary Year "
        f"{year} pack.",
        "",
        "**Originality note:** every question is generated or authored by Mentar. The NAPLAN",
        "Assessment Framework (CC BY 4.0) was read only to choose which topics belong in each",
        "year; no ACARA test item, passage or answer is reproduced. See `docs/CONTENT_LICENSES.md`.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    index = [
        "# AU_NAPLAN — NAPLAN-style practice (Australia)",
        "",
        "Mentar-authored practice in the style of Australia's NAPLAN tests, Years 3, 5, 7 and 9. "
        "Not official NAPLAN material and not endorsed by ACARA.",
        "",
    ]
    for year in (3, 5, 7, 9):
        for domain in DOMAINS:
            text = build(year, domain)
            name = f"year{year}_{domain}"
            (OUT / f"{name}.md").write_text(text, encoding="utf-8")
            index.append(f"* [{name}]({name}.md) — NAPLAN practice: {DOMAINS[domain]['name']} — Year {year}")
    (OUT / "index.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    print(f"wrote {len(list(OUT.glob('year*.md')))} templates to {OUT}")


if __name__ == "__main__":
    main()
