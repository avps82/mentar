"""NAPLAN-style practice item generators (Years 3, 5, 7, 9) -- Numeracy and
Conventions of language.

Everything here is ORIGINAL (Mentar-authored). No question, passage, word list or
answer is taken from ACARA's NAPLAN tests, public demonstration site or past
papers (ACARA owns those; see docs/CONTENT_LICENSES.md). What is borrowed is the
*shape* the framework describes: the strands, the item formats, the year-level
skills. Alignment to the framework is by topic only.

Two kinds of node live here:
  * RE-KEYED existing generators -- the same function object, registered under a
    new `nap{Y}{n|c}_...` node id so NAPLAN practice keeps its own mastery record
    apart from regular Maths/English (a node id is the skill key).
  * NEW generators (below) for NAPLAN-flavoured skills the regular packs lack:
    elapsed time, 24-hour time, reading a column graph, metric conversion,
    ratio/rates, index laws, spelling, proofreading, sentence punctuation, verb
    tense, subject-verb agreement.

The spelling bank is Python data (not a YAML file under curriculum/), so it travels
with the generators that use it: nothing extra to bundle or keep in step.
"""

from __future__ import annotations

import random
import re
import weakref
from fractions import Fraction
from functools import reduce
from math import gcd

from mentar.engine import au_english_items as _en
from mentar.engine import au_items as _au
from mentar.engine import au_junior_english_fill_items as _jen
from mentar.engine import au_junior_maths_fill_items as _jm
from mentar.engine.au_senior_maths_items import (
    AU_ESSENTIAL_Y11_GENERATORS,
    AU_ESSENTIAL_Y12_GENERATORS,
    AU_GENERAL_Y11_GENERATORS,
)
from mentar.engine.itemgen import GenFn, mc_which_is
from mentar.engine.naplan_reading import SKILLS_BY_YEAR, questions_for

_LETTERS = "ABCD"


def _mc(stem: str, options: list[str], correct_index: int, steps: tuple[str, ...] | None = None):
    """An mc4 tuple (same shape au_items._mc builds): stem, letter, choices, card."""
    return ("mc4", "mc_choice", stem, _LETTERS[correct_index], options, steps)


def _place(rng: random.Random, correct: str, wrong: list[str]) -> tuple[list[str], int]:
    """Shuffle `correct` among exactly three DISTINCT wrong options."""
    wrong = list(dict.fromkeys(w for w in wrong if w != correct))
    assert len(wrong) >= 3, f"need 3 distinct wrong options for {correct!r}, got {wrong}"
    options = [*rng.sample(wrong, 3), correct]
    rng.shuffle(options)
    return options, options.index(correct)


# ───────────────────────────── Numeracy: NEW generators ─────────────────────────────

_NAMES = ["Mia", "Ben", "Ava", "Leo", "Zara", "Noah", "Ella", "Sam", "Ruby", "Jack", "Priya", "Tom"]


def _clock12(minutes_since_midnight: int) -> str:
    h, m = divmod(minutes_since_midnight, 60)
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {suffix}"


def gen_elapsed_time_y3(rng: random.Random):
    """How many minutes between two clock times (half-hour steps)."""
    name = rng.choice(_NAMES)
    start = rng.choice([8, 9, 10, 13, 14, 15]) * 60 + rng.choice([0, 30])
    length = rng.choice([30, 60, 90, 120, 150])
    thing = rng.choice(["swimming lesson", "art class", "football training", "music lesson"])
    stem = (f"{name}'s {thing} starts at {_clock12(start)} and finishes at "
            f"{_clock12(start + length)}. How many minutes long is the {thing}?")
    return ("int", "int_exact", stem, str(length))


def gen_24h_time(rng: random.Random):
    """12-hour <-> 24-hour clock times (Year 5)."""
    h = rng.randint(1, 11)
    m = rng.choice([5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55])
    if rng.random() < 0.5:
        correct = f"{h + 12:02d}:{m:02d}"
        wrong = [f"{h:02d}:{m:02d}", f"{h + 11:02d}:{m:02d}", f"{(h + 10) % 24:02d}:{m:02d}"]
        options, idx = _place(rng, correct, wrong)
        return _mc(f"What is {h}:{m:02d} pm in 24-hour time?", options, idx)
    correct = f"{h}:{m:02d} pm"
    wrong = [f"{h}:{m:02d} am", f"{(h + 1) % 12 or 12}:{m:02d} pm", f"{(h + 11) % 12 or 12}:{m:02d} pm"]
    options, idx = _place(rng, correct, wrong)
    return _mc(f"What is {h + 12:02d}:{m:02d} in 12-hour time?", options, idx)


def gen_column_graph_read(year: int) -> GenFn:
    """Read values from a column graph, given as a short list of labelled values."""
    def gen(rng: random.Random):
        if year <= 3:
            cats = rng.sample(["Mon", "Tue", "Wed", "Thu", "Fri"], 4)
            vals = [rng.randint(2, 9) for _ in cats]
            unit, thing = "books", "read"
        else:
            cats = rng.sample(["Ava", "Ben", "Cleo", "Dev", "Eli"], 4)
            vals = [rng.choice([10, 15, 20, 25, 30, 35, 40, 45]) for _ in cats]
            unit, thing = "stickers", "collected"
        data = ", ".join(f"{c} {v}" for c, v in zip(cats, vals, strict=True))
        i, j = rng.sample(range(4), 2)
        kind = rng.choice(["diff", "total"]) if year > 3 else "diff"
        if kind == "diff":
            hi, lo = (i, j) if vals[i] >= vals[j] else (j, i)
            if vals[hi] == vals[lo]:
                vals[hi] += 5 if year > 3 else 1
                data = ", ".join(f"{c} {v}" for c, v in zip(cats, vals, strict=True))
            ans = vals[hi] - vals[lo]
            q = f"How many more {unit} did {cats[hi]} have than {cats[lo]}?" if year > 3 else \
                f"How many more {unit} were read on {cats[hi]} than on {cats[lo]}?"
        else:
            ans = vals[i] + vals[j]
            q = f"How many {unit} did {cats[i]} and {cats[j]} have altogether?"
        stem = (f"A column graph shows the number of {unit} {thing}. The height of each "
                f"column is: {data}. {q}")
        return ("int", "int_exact", stem, str(ans))
    return gen


def gen_metric_conversion(year: int) -> GenFn:
    """Whole-number metric conversions. Year 7 adds km, L and two-step lengths."""
    def gen(rng: random.Random):
        pairs = [("m", "cm", 100), ("kg", "g", 1000), ("cm", "mm", 10)]
        if year >= 7:
            pairs += [("km", "m", 1000), ("L", "mL", 1000)]
        big, small, f = rng.choice(pairs)
        if year >= 7 and rng.random() < 0.3:
            km = rng.randint(2, 9)
            m = rng.choice([100, 200, 250, 300, 400, 500, 750])
            stem = f"A track is {km} km {m} m long. How many metres long is the track?"
            return ("int", "int_exact", stem, str(km * 1000 + m))
        n = rng.randint(2, 9)
        if rng.random() < 0.5:
            return ("int", "int_exact", f"How many {small} are in {n} {big}?", str(n * f))
        total = n * f
        return ("int", "int_exact", f"How many {big} are in {total} {small}?", str(n))
    return gen


def gen_ratio_share(year: int) -> GenFn:
    """Ratio sharing (Year 7) plus rates and three-part ratios (Year 9)."""
    def gen(rng: random.Random):
        if year >= 9 and rng.random() < 0.4:
            speed = rng.choice([40, 45, 50, 60, 75, 80])
            hrs, more = rng.choice([2, 3, 4]), rng.choice([5, 6, 7])
            stem = (f"A cyclist rides {speed * hrs} km in {hrs} hours at a steady speed. "
                    f"How far does the cyclist ride in {more} hours at the same speed?")
            return ("int", "int_exact", stem, str(speed * more))
        parts = [rng.randint(1, 5), rng.randint(2, 6)]
        if year >= 9 and rng.random() < 0.5:
            parts.append(rng.randint(1, 4))
        # A ratio is written in simplest form ("2:4" is "1:2", and "2:2" is no ratio
        # a test would print), so divide out any common factor.
        common = reduce(gcd, parts)
        parts = [p // common for p in parts]
        k = rng.choice([4, 5, 6, 8, 10, 12])
        total = k * sum(parts)
        names = rng.sample(_NAMES, len(parts))
        ratio = ":".join(str(p) for p in parts)
        who = rng.randrange(len(parts))
        stem = (f"{', '.join(names[:-1])} and {names[-1]} share ${total} in the ratio {ratio}. "
                f"How many dollars does {names[who]} receive?")
        return ("int", "int_exact", stem, str(k * parts[who]))
    return gen


def gen_index_laws(rng: random.Random):
    """Index laws with one base (x^a means a copies of x multiplied together)."""
    a, b = rng.randint(2, 6), rng.randint(2, 5)
    kind = rng.choice(["mul", "div", "pow"])
    if kind == "mul":
        stem, ans = f"Simplify x^{a} × x^{b}.", a + b
        wrong = [a * b, abs(a - b) or a + b + 1, a + b + 1, a + b - 1]
    elif kind == "div":
        a = a + b
        stem, ans = f"Simplify x^{a} ÷ x^{b}.", a - b
        wrong = [a + b, a * b, a - b + 1, max(a // b, 1)]
    else:
        stem, ans = f"Simplify (x^{a})^{b}.", a * b
        wrong = [a + b, a ** b if a ** b < 400 else a * b + a, a * b + 1, a * b - 1]
    stem += " (x^n means n copies of x multiplied together.)"
    # Common slips first (add instead of multiply, etc.), then neighbours of the answer
    # as a fallback so there are always three distinct wrong options.
    wrong += [ans + 1, ans - 1, ans + 2, ans - 2, a, b]
    options, idx = _place(rng, f"x^{ans}", [f"x^{w}" for w in wrong if w > 0 and w != ans])
    return _mc(stem, options, idx)


# ───────────────────── Level fixes (curriculum check, 2026-12-30): at-level generators ─────────────────────
# NAPLAN is sat in March, so it mostly asks what was taught in EARLIER years.

def gen_add_march_y3(rng: random.Random):
    """Two-digit sums (Year 2 work), or three-digit sums with no carrying."""
    if rng.random() < 0.6:
        a, b = rng.randint(12, 69), rng.randint(11, 29)
    else:
        a = rng.randint(1, 6) * 100 + rng.randint(0, 5) * 10 + rng.randint(0, 5)
        b = rng.randint(1, 3) * 100 + rng.randint(0, 4) * 10 + rng.randint(0, 4)
    return ("int", "int_exact", f"What is {a} + {b}?", str(a + b))


def gen_sub_march_y3(rng: random.Random):
    """Two-digit subtraction, or three-digit with no borrowing."""
    if rng.random() < 0.6:
        a = rng.randint(31, 99)
        b = rng.randint(11, a - 10)
    else:
        a = rng.randint(3, 9) * 100 + rng.randint(3, 9) * 10 + rng.randint(3, 9)
        b = rng.randint(1, 2) * 100 + rng.randint(0, 3) * 10 + rng.randint(0, 3)
    return ("int", "int_exact", f"What is {a} − {b}?", str(a - b))


def gen_fraction_of_amount(rng: random.Random):
    """A unit fraction of a collection ("1/4 of 20")."""
    d = rng.choice([2, 3, 4, 5, 10])
    part = rng.randint(2, 9)
    thing = rng.choice(["stickers", "marbles", "cards", "apples", "shells"])
    name = rng.choice(_NAMES)
    stem = f"{name} has {d * part} {thing} and gives away 1/{d} of them. How many {thing} is that?"
    return ("int", "int_exact", stem, str(part))


def gen_mode(rng: random.Random):
    """The most common value in a short list."""
    mode = rng.randint(2, 12)
    others = rng.sample([v for v in range(1, 15) if v != mode], 3)
    data = [mode] * 3 + others
    rng.shuffle(data)
    return ("int", "int_exact",
            f"The number of goals in six games was {', '.join(map(str, data))}. Which number came up most often?",
            str(mode))


def gen_discount(rng: random.Random):
    """A percentage discount on a friendly price."""
    pct = rng.choice([10, 20, 25, 50])
    price = rng.choice([20, 40, 60, 80, 100, 120, 200])
    stem = (f"A jacket costs ${price}. It is on sale for {pct}% off. "
            "How many dollars do you save?")
    return ("int", "int_exact", stem, str(price * pct // 100))


def gen_area_rectangle(rng: random.Random):
    a, b = rng.randint(3, 15), rng.randint(2, 12)
    return ("int", "int_exact",
            f"A rectangle is {a} m long and {b} m wide. What is its area in square metres?", str(a * b))


def _choice(stem: str, table: list[tuple[str, tuple[str, str, str]]]) -> GenFn:
    """One right and three wrong punctuations of the same words, authored row by row.

    The stem quotes the bare words, so each row is its own question: the no-repeat window
    keys an mc4 item on its stem, and one fixed stem made every row look the same."""
    def gen(rng: random.Random):
        right, wrong = rng.choice(table)
        options, idx = _place(rng, right, list(wrong))
        bare = " ".join(re.sub(r"[,;:()—–.]", " ", right).split())
        return _mc(f"{stem}\n\n“{bare}”", options, idx)
    return gen


def _fill(rows: list[tuple[str, str, tuple[str, str, str]]], lead: str) -> GenFn:
    """A sentence with a gap; the sentence is in the question so each row is its own question."""
    def gen(rng: random.Random):
        sentence, right, wrong = rng.choice(rows)
        options, idx = _place(rng, right, list(wrong))
        return _mc(f"{lead}\n\n“{sentence}”", options, idx)
    return gen


# Year 3: comparing words, asked without the terms "comparative" or "superlative".
# A superlative row needs "of all" or "ever": "Sam is the tall child in the class" is good
# English, so "tall" would fit too. Two-syllable words get double forms as the "more/most"
# option, since "most funny" and "more heavy" are heard and printed.
_COMPARING = [
    ("Of all the children in the class, Sam is the _____.", "tallest", ("taller", "tall", "more tall")),
    ("A horse is _____ than a dog.", "bigger", ("biggest", "big", "more big")),
    ("Today is _____ than yesterday.", "colder", ("coldest", "cold", "more cold")),
    ("That was the _____ joke I have ever heard.", "funniest", ("funnier", "funny", "most funniest")),
    ("My bag is _____ than yours.", "heavier", ("heaviest", "heavy", "more heavier")),
    ("Of all the animals on land, the cheetah is the _____.", "fastest", ("faster", "fast", "more fast")),
    ("This path is _____ than that one.", "longer", ("longest", "long", "more long")),
    ("Of all the months on the trip, January was the _____.", "hottest", ("hotter", "hot", "most hot")),
]
gen_comparing_words = _fill(_COMPARING, "Choose the word that fits the gap.")

gen_punct_marks_y7 = _choice("Which sentence is punctuated correctly?", [
    ("We packed three things: a hat, a towel and some water.",
     ("We packed three things, a hat: a towel and some water.",
      "We packed: three things a hat, a towel and some water.",
      "We packed three things a hat, a towel: and some water.")),
    ("Our teacher (who loves maths) set a puzzle.",
     ("Our teacher (who loves maths set) a puzzle.",
      "Our teacher who (loves maths) set, a puzzle.",
      "Our (teacher who loves maths set) a puzzle.")),
    ("Although it was raining, we played outside.",
     ("Although it was, raining we played outside.",
      "Although it was raining we, played outside.",
      "Although, it was raining we played outside.")),
    ("My brother, who is nine, can juggle.",
     ("My brother, who is nine can juggle.",
      "My brother who is nine, can juggle.",
      "My brother who, is nine, can juggle.")),
    ("The recipe needs two items: flour and eggs.",
     ("The recipe needs: two items flour and eggs.",
      "The recipe needs two: items flour and eggs.",
      "The recipe needs two items flour: and eggs.")),
    ("After lunch, the class returned to the library.",
     ("After, lunch the class returned to the library.",
      "After lunch the class, returned to the library.",
      "After lunch the class returned, to the library.")),
])

gen_punct_marks_y9 = _choice("Which sentence is punctuated correctly?", [
    ("The match was cancelled; the oval was under water.",
     ("The match was cancelled, the oval was under water.",
      "The match was; cancelled the oval was under water.",
      "The match was cancelled the oval; was under water.")),
    ("She had one goal: to finish the race.",
     ("She had one goal; to finish the race.",
      "She had: one goal to finish the race.",
      "She had one: goal to finish the race.")),
    ("We visited Perth, Western Australia; Hobart, Tasmania; and Darwin.",
     ("We visited Perth; Western Australia, Hobart; Tasmania, and Darwin.",
      "We visited Perth, Western Australia, Hobart; Tasmania and, Darwin.",
      "We visited Perth: Western Australia, Hobart: Tasmania and Darwin.")),
    ("I wanted to go; however, the tickets had sold out.",
     ("I wanted to go, however the tickets had sold out.",
      "I wanted to go however; the tickets had sold out.",
      "I wanted to go; however the, tickets had sold out.")),
    ("Three players – Ali, Mei and Tom – scored goals.",
     ("Three players – Ali, Mei and Tom scored goals.",
      "Three players Ali – Mei and Tom – scored goals.",
      "Three – players Ali, Mei and Tom – scored goals.")),
    ("The experiment failed: the battery was flat.",
     ("The experiment failed, the battery was flat.",
      "The experiment: failed the battery was flat.",
      "The experiment failed the battery: was flat.")),
])


# ───────────── Harder and missing own-year variants (curriculum check follow-up, 2026-12-30) ─────────────

def gen_unit_fractions_y3(rng: random.Random):
    """Only the Year 3 unit fractions (ACARA AC9M3N02 plus halves/quarters/eighths)."""
    while True:
        item = _au._gen_unit_fractions(rng)
        parts = re.search(r"into (\d+) equal", item[2])
        if not parts or int(parts[1]) in (2, 3, 4, 5, 8, 10):
            return item


def gen_division_whole(rng: random.Random):
    """One-digit divisor, no remainder, in a context."""
    d, q = rng.randint(3, 9), rng.randint(12, 60)
    thing, group = rng.choice([("pencils", "boxes"), ("chairs", "rows"), ("cards", "piles"), ("eggs", "trays")])
    return ("int", "int_exact",
            f"{d * q} {thing} are shared equally into {d} {group}. How many {thing} are in each?", str(q))


def gen_hundredths(rng: random.Random):
    """Adding money-style decimals with hundredths."""
    a, b = rng.randint(105, 895), rng.randint(105, 895)
    if a % 10 == 0:
        a += 5
    total = a + b
    return ("decimal", "decimal_exact", f"What is {a / 100:.2f} + {b / 100:.2f}?", f"{total / 100:.2f}")


def gen_chance_fraction(rng: random.Random):
    """Probability of one colour as a fraction (Year 5, AC9M5P01)."""
    red, blue = rng.sample(range(1, 8), 2)
    total = red + blue
    right = f"{red}/{total}"
    wrong, values = [], {Fraction(red, total)}
    for option in (f"{blue}/{total}", f"{red}/{blue}", f"{blue}/{red}", f"{red + 1}/{total + 1}", f"1/{total}"):
        value = Fraction(*map(int, option.split("/")))
        if value not in values:  # 4/6 beside 2/3 is one wrong answer twice
            values.add(value)
            wrong.append(option)
    options, idx = _place(rng, right, wrong)
    return _mc(f"A bag holds {red} red and {blue} blue marbles. You take one without looking. "
               "What is the chance it is red?", options, idx)


def gen_equations_times(rng: random.Random):
    """One-step equations with multiplication and division."""
    k, x = rng.randint(3, 12), rng.randint(3, 12)
    if rng.random() < 0.5:
        return ("int", "int_exact", f"If {k} × x = {k * x}, what is x?", str(x))
    return ("int", "int_exact", f"If x ÷ {k} = {x}, what is x?", str(k * x))


def gen_index_numeric(rng: random.Random):
    """Index laws with a number as the base."""
    base, a, b = rng.choice([2, 3, 5, 7, 10]), rng.randint(2, 6), rng.randint(2, 5)
    if rng.random() < 0.5:
        stem, ans = f"{base}^{a} × {base}^{b} = {base}^?", a + b
    else:
        stem, ans = f"{base}^{a + b} ÷ {base}^{b} = {base}^?", a
    return ("int", "int_exact", f"What number goes in place of the question mark? {stem}", str(ans))


def gen_equations_both_sides(rng: random.Random):
    """ax + b = cx + d with a whole-number answer."""
    x = rng.randint(2, 12)
    c = rng.randint(2, 5)
    a = c + rng.randint(1, 5)
    b = rng.randint(1, 15)
    d = a * x + b - c * x
    return ("int", "int_exact", f"If {a}x + {b} = {c}x + {d}, what is x?", str(x))


def gen_mean_new_score(rng: random.Random):
    """The score needed to reach a mean (Year 9 data reasoning)."""
    n = rng.choice([3, 4])
    scores = [rng.randint(10, 18) for _ in range(n)]
    target = rng.randint(12, 18)
    need = target * (n + 1) - sum(scores)
    while need <= 0:
        target += 1
        need = target * (n + 1) - sum(scores)
    name = rng.choice(_NAMES)
    return ("int", "int_exact",
            f"{name}'s scores are {', '.join(map(str, scores))}. What score is needed next time "
            f"for the mean of all {n + 1} scores to be {target}?", str(need))


def gen_triangular_prism(rng: random.Random):
    base, height, length = rng.choice([4, 6, 8, 10, 12]), rng.randint(3, 9), rng.randint(5, 20)
    return ("int", "int_exact",
            f"A prism is {length} cm long. Its end is a triangle with base {base} cm and height "
            f"{height} cm. What is the volume of the prism in cubic centimetres?",
            str(base * height // 2 * length))


def gen_map_scale(rng: random.Random):
    km, cm = rng.choice([2, 5, 10, 20, 25, 50]), rng.randint(3, 15)
    return ("int", "int_exact",
            f"On a map, 1 cm stands for {km} km. Two towns are {cm} cm apart on the map. "
            "How many kilometres apart are they?", str(km * cm))


# ──────────────────────── Conventions: spelling bank (NEW, original) ────────────────────────
# word -> three DISTINCT misspellings that are not words. AU spelling is the standard
# (so "favorite"-type US forms are deliberately absent, not offered as wrong answers).
# Nor may a "misspelling" be a real word or a dictionary-listed informal form: "friand"
# (an almond cake), "materiel", "calender", "thru", "enuf" were all once listed here.

_SPELL = {
    3: {
        "because": ("becuase", "becouse", "becase"), "friend": ("freind", "frend", "frind"),
        "said": ("siad", "saied", "sayed"), "again": ("aggain", "agian", "agane"),
        "different": ("diffrent", "diferent", "differant"),
        "beautiful": ("beutiful", "beautifull", "butiful"),
        "believe": ("beleive", "beleev", "beleve"), "bought": ("bougt", "bawt", "boght"),
        "caught": ("cought", "caugt", "cawt"), "choose": ("chooze", "choos", "chewse"),
        "enough": ("enouf", "enogh", "inough"), "every": ("evry", "evary", "evrey"),
        "heard": ("heared", "herad", "hearrd"), "island": ("iland", "islan", "ieland"),
        "knew": ("kneu", "knw", "knue"), "learn": ("lern", "learne", "laern"),
        "minute": ("minit", "minnute", "minuite"),
        "neighbour": ("nieghbour", "naybour", "neigbour"),
        "often": ("offen", "ofen", "oftan"), "people": ("peeple", "peopel", "pepole"),
        "quiet": ("quiat", "quiett", "qiuet"), "straight": ("stright", "straigt", "straite"),
        "through": ("throo", "throgh", "thorugh"), "thought": ("thougth", "thougt", "thaught"),
        "tomorrow": ("tommorow", "tomorow", "tomorrw"), "usually": ("usualy", "usally", "usualley"),
        "whole": ("whol", "wholl", "whoel"), "year": ("yeer", "yeare", "yaer"),
        "young": ("yung", "youg", "yonng"), "write": ("writte", "wrte", "wirte"),
    },
    5: {
        "necessary": ("neccessary", "necesary", "necessery"),
        "separate": ("seperate", "separete", "sepparate"),
        "definitely": ("definately", "definitly", "defanitely"),
        "environment": ("enviroment", "envirnment", "enviornment"),
        "government": ("goverment", "governmant", "govenment"),
        "interesting": ("intresting", "interresting", "intersting"),
        "library": ("libary", "librery", "libarry"), "material": ("matrial", "materal", "meterial"),
        "occasion": ("occassion", "ocasion", "occation"),
        "parliament": ("parliment", "parlament", "parliamant"),
        "particular": ("particuler", "perticular", "particlar"),
        "privilege": ("priviledge", "privelege", "privilage"), "queue": ("quue", "queu", "queeu"),
        "receive": ("recieve", "receve", "receeve"), "recognise": ("recognice", "reconise", "recogise"),
        "restaurant": ("restaraunt", "resturant", "restaurent"),
        "sentence": ("sentance", "sentense", "sentece"), "special": ("speshal", "specail", "specal"),
        "surprise": ("suprise", "supprise", "surprice"),
        "temperature": ("temprature", "temperture", "tempreture"),
        "vegetable": ("vegetible", "vegtable", "vegatable"), "address": ("adress", "addres", "adddress"),
        "argument": ("arguement", "arguemnt", "argumant"),
        "beginning": ("begining", "beggining", "beginnning"),
        "business": ("buisness", "bussiness", "busness"), "calendar": ("callendar", "calandar", "calander"),
        "category": ("catagory", "categorey", "cateogry"),
        "committee": ("commitee", "comittee", "commmittee"),
        "disappear": ("dissapear", "disapear", "disappeer"), "embarrass": ("embarass", "embaras", "embaress"),
    },
    7: {
        "accommodation": ("accomodation", "acommodation", "accommadation"),
        "acquaintance": ("aquaintance", "acquaintence", "acquantance"),
        "apparent": ("apparant", "aparent", "apparrent"),
        "appearance": ("appearence", "apearance", "appearanse"), "awkward": ("akward", "awkword", "aukward"),
        "conscience": ("conscence", "consience", "concience"), "conscious": ("concious", "consious", "conscius"),
        "curiosity": ("curiousity", "curiosty", "curosity"),
        "desperate": ("desparate", "desperet", "despirate"), "develop": ("divelop", "devellop", "devolop"),
        "dilemma": ("dilema", "dillemma", "dilemna"), "discipline": ("disipline", "disciplin", "discepline"),
        "exaggerate": ("exagerate", "exaggarate", "exagggerate"),
        "existence": ("existance", "existense", "exsistence"),
        "fascinate": ("facinate", "fascinat", "fasinate"), "foreign": ("foriegn", "foreing", "forein"),
        "guarantee": ("garantee", "guarentee", "guarante"), "harass": ("harrass", "herass", "harras"),
        "height": ("hieght", "heigth", "heigt"), "humorous": ("humourous", "humerous", "humorus"),
        "immediately": ("immediatly", "imediately", "immedietly"),
        "independent": ("independant", "indepedent", "independint"),
        "knowledge": ("knowlege", "knowladge", "knowledgee"),
        "maintenance": ("maintainance", "maintenence", "maintanence"),
        "mischievous": ("mischievious", "mischevous", "misschievous"),
        "noticeable": ("noticable", "noticeble", "notisable"),
        "occurrence": ("occurence", "occurrance", "ocurrence"),
        "persistent": ("persistant", "perisistent", "persistint"),
        "physical": ("physicle", "phisical", "physicall"),
        "pronunciation": ("pronounciation", "pronunciaton", "pronuncition"),
    },
    9: {
        "ambiguous": ("ambigous", "ambiguos", "ambigeous"), "anonymous": ("anonomous", "anonymus", "annonymous"),
        "bureaucracy": ("beaurocracy", "bureacracy", "buracracy"),
        "camouflage": ("camoflage", "camouflague", "camouflaje"),
        "catastrophe": ("catastrofe", "catastrophy", "catastrope"),
        "colleague": ("collegue", "colleage", "coleague"),
        "conscientious": ("conscientous", "consientious", "concientious"),
        "controversy": ("contraversy", "controvercy", "controvarsy"),
        "correspondence": ("correspondance", "corespondence", "correspondense"),
        "criticism": ("critisism", "critcism", "critisicm"), "eligible": ("eligable", "elegible", "eligeble"),
        "entrepreneur": ("entrepeneur", "enterpreneur", "entreprenuer"),
        "fluorescent": ("fluorescant", "flourescent", "fluoresent"),
        "hierarchy": ("heirarchy", "hierachy", "hiearchy"), "hypocrisy": ("hypocricy", "hipocrisy", "hypocracy"),
        "jeopardy": ("jeapordy", "jeopardey", "jepardy"), "labyrinth": ("labrynth", "labirinth", "labyrinthe"),
        "liaison": ("liason", "liaision", "laison"),
        "miscellaneous": ("miscelaneous", "miscellanious", "miscellaneus"),
        "perseverance": ("perserverance", "perseverence", "persevarance"),
        "phenomenon": ("phenomenom", "phenomonon", "phenomenan"),
        "plagiarism": ("plagarism", "plagiarisim", "plaigarism"),
        "questionnaire": ("questionaire", "questionnair", "quesionnaire"), "rhythm": ("rythm", "rhythem", "rhythym"),
        "sacrilegious": ("sacreligious", "sacrilegeous", "sacrilegous"),
        "silhouette": ("silhoutte", "silouette", "silhouete"),
        "surveillance": ("surveilance", "surveillence", "survaillance"),
        "unanimous": ("unanimus", "unamimous", "unanimouse"), "vacuum": ("vaccum", "vacum", "vacuume"),
        "pursue": ("persue", "pursew", "pursu"),
    },
}

# Sentences for proofreading: `{w}` is filled with ONE misspelling of the named bank word.
_PROOF_FIRST = {
    3: {"because": "I stayed inside {w} it was raining.", "friend": "My best {w} lives down the street.",
        "again": "Please read the story {w}.", "different": "The two puppies look very {w}.",
        "beautiful": "The garden looked {w} in spring.", "people": "Many {w} came to the picnic.",
        "heard": "We {w} a loud noise last night.", "tomorrow": "We are going to the zoo {w}.",
        "every": "She walks to school {w} day.", "usually": "Dad {w} makes pancakes on Sunday."},
    5: {"necessary": "It is {w} to wear a helmet when riding.",
        "library": "We borrowed three books from the school {w}.",
        "environment": "We should look after our {w}.", "government": "The {w} announced a new park.",
        "temperature": "The {w} dropped overnight.", "vegetable": "Broccoli is my favourite {w}.",
        "special": "Today is a {w} day for our class.", "receive": "I hope to {w} a letter soon.",
        "separate": "Please {w} the red blocks from the blue ones.", "business": "Her uncle runs a small {w}."},
    7: {"immediately": "Please come inside {w}.", "independent": "She is a very {w} learner.",
        "knowledge": "Reading builds your {w} of the world.", "height": "The {w} of the tower surprised us.",
        "noticeable": "The difference was clearly {w}.", "persistent": "A {w} effort pays off.",
        "foreign": "He studied a {w} language.", "awkward": "The silence felt {w}.",
        "develop": "Scientists hope to {w} a new battery.",
        "curiosity": "Her {w} led her to ask many questions."},
    9: {"controversy": "The plan caused great {w} in the town.", "rhythm": "The drummer kept a steady {w}.",
        "surveillance": "The shop installed {w} cameras.", "colleague": "My {w} helped me finish the report.",
        "questionnaire": "Students completed a short {w}.", "unanimous": "The vote was {w}.",
        "hierarchy": "Ants live in a strict {w}.", "jeopardy": "The delay put the project in {w}.",
        "plagiarism": "Copying someone's work without credit is {w}.",
        "catastrophe": "The flood was a terrible {w}."},
}


# The rest of the bank, so EVERY word has a sentence (a spelling question is now a sentence
# with a blank, which also makes each question's text unique -- see gen_spelling_choice).
_PROOF_REST = {
    3: {
        "said": "Mum {w} we could go to the park.",
        "believe": "I {w} that you can do it.",
        "bought": "Dad {w} fresh bread at the shop.",
        "caught": "She {w} the ball with both hands.",
        "choose": "You can {w} one book to borrow.",
        "enough": "We have {w} apples for everyone.",
        "island": "We sailed to a small {w} in the bay.",
        "knew": "He {w} the answer straight away.",
        "learn": "We {w} new songs in music class.",
        "minute": "Please wait one {w} while I find my shoes.",
        "neighbour": "Our {w} has a friendly dog.",
        "often": "We {w} walk to school together.",
        "quiet": "The library is a {w} place.",
        "straight": "Draw a {w} line with your ruler.",
        "through": "The train went {w} the long tunnel.",
        "thought": "I {w} it would rain today.",
        "whole": "She ate the {w} sandwich.",
        "year": "My brother starts school next {w}.",
        "young": "The {w} puppy chased its tail.",
        "write": "Please {w} your name at the top."
    },
    5: {
        "definitely": "I will {w} bring my hat to the picnic.",
        "interesting": "The museum visit was very {w}.",
        "material": "The shirt is made from soft {w}.",
        "occasion": "A birthday is a happy {w}.",
        "parliament": "Laws for the country are made in {w}.",
        "particular": "Is there a {w} book you want?",
        "privilege": "It is a {w} to meet the author.",
        "queue": "We stood in a long {w} for ice cream.",
        "recognise": "Did you {w} the girl in the photo?",
        "restaurant": "We ate dinner at a {w} by the river.",
        "sentence": "Every {w} must begin with a capital letter.",
        "surprise": "The party was a lovely {w}.",
        "address": "Write your {w} on the envelope.",
        "argument": "She made a clear {w} for a later bedtime.",
        "beginning": "The {w} of the story was exciting.",
        "calendar": "Circle the date on the {w}.",
        "category": "Sort the animals into each {w}.",
        "committee": "The school {w} meets on Tuesdays.",
        "disappear": "Watch the coin {w} in the magician's hand.",
        "embarrass": "Please do not {w} your little brother."
    },
    7: {
        "accommodation": "The hotel offers cheap {w} for students.",
        "acquaintance": "She is an {w} of my aunt.",
        "apparent": "It was {w} that he had not studied.",
        "appearance": "His sudden {w} startled the cat.",
        "conscience": "A clear {w} helps you sleep well.",
        "conscious": "He was {w} of the noise behind him.",
        "desperate": "The hikers made a {w} call for help.",
        "dilemma": "She faced a difficult {w} about which team to join.",
        "discipline": "Practice takes {w} and patience.",
        "exaggerate": "Please do not {w} the size of the fish.",
        "existence": "Scientists debated the {w} of life elsewhere.",
        "fascinate": "Space facts {w} my younger sister.",
        "guarantee": "The shop will {w} the repair for a year.",
        "harass": "It is wrong to {w} other students online.",
        "humorous": "The comedian told a {w} story.",
        "maintenance": "The bridge is closed for {w} this week.",
        "mischievous": "The {w} puppy hid my shoes.",
        "occurrence": "A rainbow here is a rare {w}.",
        "physical": "Swimming is good {w} exercise.",
        "pronunciation": "Her {w} of the French word was perfect."
    },
    9: {
        "ambiguous": "The instructions were {w} and easy to misread.",
        "anonymous": "The donor chose to remain {w}.",
        "bureaucracy": "Too much {w} slowed the project down.",
        "camouflage": "The lizard's {w} hid it from predators.",
        "conscientious": "She is a {w} student who checks her work.",
        "correspondence": "The two friends kept up their {w} for years.",
        "criticism": "He accepted the {w} calmly.",
        "eligible": "Only students over twelve are {w} to enter.",
        "entrepreneur": "The young {w} started her own business.",
        "fluorescent": "Cyclists wear {w} vests at dusk.",
        "hypocrisy": "Many people saw his {w} as unfair.",
        "labyrinth": "The maze was a confusing {w}.",
        "liaison": "She acts as a {w} between the two schools.",
        "miscellaneous": "The drawer was full of {w} items.",
        "perseverance": "Her {w} won her the race in the end.",
        "phenomenon": "An eclipse is a natural {w}.",
        "sacrilegious": "Some found the joke {w}.",
        "silhouette": "We saw her {w} against the window.",
        "vacuum": "Sound cannot travel in a {w}.",
        "pursue": "He plans to {w} a career in science."
    }
}
_PROOF = {y: {**_PROOF_FIRST[y], **_PROOF_REST[y]} for y in _PROOF_FIRST}


# Easier words (curriculum check: every year's list sat in the top band, so an average speller
# met nothing they could do). Same rules: three misspellings that are not words.
_SPELL_EASY = {
    3: {
        "went": ("wint", "whent", "wentt"),
        "night": ("nihgt", "nigth", "niht"),
        "train": ("trane", "trayn", "trian"),
        "happy": ("hapy", "happey", "hapey"),
        "green": ("grene", "gren", "greun"),
        "school": ("schoool", "schol", "scool"),
        "three": ("thre", "threa", "tharee"),
        "house": ("houce", "howse", "huose"),
        "mother": ("mothre", "mothor", "mothar"),
        "little": ("littel", "litle", "lital"),
        "where": ("whear", "wher", "wehre"),
        "water": ("warter", "watta", "watar"),
        "family": ("famly", "familey", "famaly"),
        "rain": ("rane", "rayn", "rian"),
        "jump": ("jumpt", "jomp", "jummp"),
    },
    5: {
        "stopped": ("stopd", "stoppt", "stoppd"),
        "hoping": ("hopeing", "hopeng", "hopin"),
        "carried": ("carryed", "carred", "carrid"),
        "answer": ("anwser", "answar", "ansewr"),
        "weather": ("weathr", "weathar", "waether"),
        "station": ("staton", "stashun", "stasion"),
        "circle": ("circel", "sircle", "cirkle"),
        "remember": ("remeber", "rememmber", "remembor"),
        "country": ("countery", "contry", "coutnry"),
        "decide": ("descide", "deside", "decied"),
        "early": ("erly", "earley", "eerly"),
        "finally": ("finaly", "finelly", "finnally"),
        "suddenly": ("sudenly", "suddenley", "suddnly"),
        "journey": ("journy", "jurney", "jorney"),
        "thought": ("thougth", "thougt", "thaught"),
    },
    7: {
        "actually": ("actualy", "acturally", "actully"),
        "although": ("allthough", "althogh", "althouh"),
        "decision": ("desision", "decison", "decission"),
        "excellent": ("excelent", "exellent", "excellant"),
        "favourite": ("favourit", "favrite", "faverite"),
        "interested": ("intrested", "interessted", "interisted"),
        "opposite": ("oposite", "opposit", "opisite"),
        "probably": ("probly", "probaly", "probabley"),
        "surprised": ("suprised", "surprissed", "surpised"),
        "beginning": ("begining", "beggining", "beginnning"),
        "different": ("diffrent", "diferent", "differant"),
        "disappear": ("dissapear", "disapear", "disappeer"),
        "important": ("importent", "importnat", "inportant"),
        "separate": ("seperate", "separete", "sepparate"),
        "necessary": ("neccessary", "necesary", "necessery"),
    },
    9: {
        "frequently": ("frequentley", "frequenly", "freqently"),
        "package": ("packege", "pacage", "packadge"),
        "dividing": ("deviding", "divideing", "dividding"),
        "mystery": ("mystary", "mysterey", "mystry"),
        "achieve": ("acheive", "achive", "acheeve"),
        "recommend": ("reccommend", "recomend", "reccomend"),
        "occasion": ("occassion", "ocasion", "occation"),
        "environment": ("enviroment", "envirnment", "enviornment"),
        "government": ("goverment", "governmant", "govenment"),
        "immediately": ("immediatly", "imediately", "immedietly"),
        "knowledge": ("knowlege", "knowladge", "knowledgee"),
        "success": ("sucess", "succes", "sucsess"),
        "possession": ("posession", "possesion", "possesssion"),
        "schedule": ("shedule", "scedule", "schedual"),
        "definitely": ("definately", "definitly", "defanitely"),
    },
}
_PROOF_EASY = {
    3: {
        "went": "We {w} home after school.",
        "night": "The stars came out at {w}.",
        "train": "We caught the {w} to the city.",
        "happy": "The puppy looked very {w}.",
        "green": "The frog is bright {w}.",
        "school": "Our {w} has a big garden.",
        "three": "I saw {w} ducks on the pond.",
        "house": "Their {w} has a red door.",
        "mother": "His {w} packed the lunch.",
        "little": "A {w} bird sat on the fence.",
        "where": "Tell me {w} you put the ball.",
        "water": "Please fill the glass with {w}.",
        "family": "My {w} went camping.",
        "rain": "The {w} fell all morning.",
        "jump": "Can you {w} over the puddle?",
    },
    5: {
        "stopped": "The bus {w} at the corner.",
        "hoping": "We are {w} for a sunny day.",
        "carried": "Dad {w} the box inside.",
        "answer": "She knew the {w} straight away.",
        "weather": "The {w} turned cold.",
        "station": "Meet me at the train {w}.",
        "circle": "Draw a {w} on the page.",
        "remember": "I will {w} to bring my book.",
        "country": "Australia is a large {w}.",
        "decide": "We could not {w} which game to play.",
        "early": "The baker starts work {w}.",
        "finally": "The rain {w} stopped.",
        "suddenly": "The lights went out {w}.",
        "journey": "The {w} took two days.",
        "thought": "I {w} about the question.",
    },
    7: {
        "actually": "The test was {w} quite fair.",
        "although": "We walked, {w} it was hot.",
        "decision": "It was a difficult {w}.",
        "excellent": "Your project is {w}.",
        "favourite": "Soccer is my {w} sport.",
        "interested": "He is {w} in space.",
        "opposite": "The shop is {w} the park.",
        "probably": "It will {w} rain tonight.",
        "surprised": "We were {w} by the result.",
        "beginning": "Start at the {w} of the page.",
        "different": "Each team chose a {w} colour.",
        "disappear": "The fog will {w} by noon.",
        "important": "It is {w} to drink water.",
        "separate": "Keep the two piles {w}.",
        "necessary": "A permission note is {w}.",
    },
    9: {
        "frequently": "Buses run {w} on weekdays.",
        "package": "A {w} arrived this morning.",
        "dividing": "We finished by {w} the work fairly.",
        "mystery": "The missing key is still a {w}.",
        "achieve": "You can {w} your goal with practice.",
        "recommend": "I would {w} this book.",
        "occasion": "It was a special {w}.",
        "environment": "The factory must protect the {w}.",
        "government": "The {w} announced the plan.",
        "immediately": "Please leave the building {w}.",
        "knowledge": "Her {w} of history is wide.",
        "success": "The concert was a great {w}.",
        "possession": "The trophy is now in our {w}.",
        "schedule": "Check the train {w} before you go.",
        "definitely": "I will {w} be there.",
    },
}
for _y in _SPELL:
    _SPELL[_y].update(_SPELL_EASY[_y])
    _PROOF[_y].update(_PROOF_EASY[_y])


def spelling_words(year: int) -> tuple[list[str], list[str]]:
    """(easier words, harder words) for one year, for the timed spelling test."""
    easy = list(_SPELL_EASY[year])
    return easy, [w for w in _SPELL[year] if w not in _SPELL_EASY[year]]


def spelling_sentence(year: int, word: str) -> str:
    """The word's sentence, with `{w}` where it goes."""
    return _PROOF[year][word]


def misspelling(year: int, word: str) -> str:
    """The one fixed misspelling a proofreading question shows for this word."""
    return _SPELL[year][word][sum(map(ord, word)) % 3]


def gen_spelling_choice(year: int) -> GenFn:
    """Pick the right spelling to finish a sentence.

    The sentence is in the question on purpose: the no-repeat window keys a multiple-choice
    item on its question text (itemgen._dedup_key), so a stem that never changes ("Which
    word is spelt correctly?") makes every draw look new and the window never fires.
    With the sentence in the stem each word is a distinct question, and it also asks the
    child to spell a word in context, as the real test does."""
    bank, sentences = _SPELL[year], _PROOF[year]

    def gen(rng: random.Random):
        word = rng.choice(list(bank))
        options, idx = _place(rng, word, list(bank[word]))
        blank = sentences[word].format(w="_____")
        return _mc(f"Choose the correct spelling for the gap.\n\n“{blank}”", options, idx)
    return gen


def gen_proofread_typed(year: int) -> GenFn:
    """Find the misspelt word and type it correctly, as the real test asks."""
    sentences = _PROOF[year]

    def gen(rng: random.Random):
        word = rng.choice(list(sentences))
        sentence = sentences[word].format(w=misspelling(year, word))
        problem = f"One word here is spelt incorrectly. Type it correctly.\n\n“{sentence}”"
        return ("word", "word_exact", problem, word)
    return gen


def gen_proofread_choice(year: int) -> GenFn:
    bank, sentences = _SPELL[year], _PROOF[year]

    def gen(rng: random.Random):
        word = rng.choice(list(sentences))
        # One fixed misspelling per word: the question text (which carries the misspelling)
        # must be the same each time this word comes up, or the no-repeat window cannot see it.
        bad = bank[word][sum(map(ord, word)) % 3]
        sentence = sentences[word].format(w=bad)
        tokens = [t.strip(".,!?\"'") for t in sentence.split()]
        others = list(dict.fromkeys(t for t in tokens if t != bad and len(t) >= 2))
        # Content words make the better distractors ("is" is never the spelling error),
        # so offer the longer words first and fall back to short ones only if needed.
        long_w = [t for t in others if len(t) > 3]
        short_w = [t for t in others if len(t) <= 3]
        rng.shuffle(long_w)
        picked = (long_w + short_w)[:3]
        options = [*picked, bad]
        rng.shuffle(options)
        idx = options.index(bad)
        stem = f"One word in this sentence is spelt incorrectly. Which word is it?\n\n“{sentence}”"
        return _mc(stem, options, idx)
    return gen


# ───────────────────── Conventions: grammar and punctuation (NEW, original) ─────────────────────

_SENT = [  # (words, kind) kind: "." statement, "?" question, "!" exclamation
    ("the bus leaves at four o'clock", "."), ("what time does the bus leave", "?"),
    ("we are going to the beach on Saturday", "."), ("where did you put my hat", "?"),
    ("watch out for the wet floor", "!"), ("my sister plays the violin", "."),
    ("how many apples are in the bowl", "?"), ("what a huge wave that was", "!"),
    ("the library closes at five", "."), ("can we start the game now", "?"),
    ("I won the race", "!"), ("our class planted a vegetable garden", "."),
]


def gen_sentence_punctuation(year: int) -> GenFn:
    def gen(rng: random.Random):
        words, mark = rng.choice(_SENT)
        correct = words[0].upper() + words[1:] + mark
        # Only a mark that is really WRONG for the sentence may be a distractor. A
        # statement or command can end in "." or "!" ("I won the race." is as correct
        # as "I won the race!"), so for those the only wrong end mark is "?"; a
        # question is wrong with either "." or "!".
        wrong_marks = ".!" if mark == "?" else "?"
        wrong = [
            words[0].lower() + words[1:] + mark,                       # no capital letter
            *(words[0].upper() + words[1:] + m for m in wrong_marks),  # wrong end mark
            words[0].upper() + words[1:],                              # no end mark
        ]
        options, idx = _place(rng, correct, wrong)
        # The stem quotes the bare words so it differs per sentence: the no-repeat
        # window keys an mc4 item on its stem, and one fixed stem defeated it.
        stem = f"Which is the correct way to punctuate these words?\n\n“{words}”"
        return _mc(stem, options, idx)
    return gen


_SUBJ_S = ["Mia", "Our teacher", "My uncle", "The boy", "Grandpa", "Ella", "The coach"]
_TENSE = [  # (present, past, future, present continuous) -- all after a singular subject
    ("plays soccer on Fridays", "played soccer on Fridays", "will play soccer on Fridays", "is playing soccer on Fridays"),
    ("paints a picture", "painted a picture", "will paint a picture", "is painting a picture"),
    ("climbs the tall tree", "climbed the tall tree", "will climb the tall tree", "is climbing the tall tree"),
    ("bakes a cake", "baked a cake", "will bake a cake", "is baking a cake"),
    ("visits the museum", "visited the museum", "will visit the museum", "is visiting the museum"),
    ("feeds the ducks", "fed the ducks", "will feed the ducks", "is feeding the ducks"),
    ("runs to school", "ran to school", "will run to school", "is running to school"),
    ("writes a letter", "wrote a letter", "will write a letter", "is writing a letter"),
]


def gen_verb_tense(year: int) -> GenFn:
    def gen(rng: random.Random):
        rows = rng.sample(_TENSE, 4)
        subs = rng.sample(_SUBJ_S, 4)
        labels = ["the present tense", "the past tense", "the future tense"]
        if year >= 5:
            # "is playing" is ALSO a present tense, so once present continuous is in
            # the table the plain present must be named "simple present", or "Which
            # sentence is in the present tense?" has two right answers.
            labels[0] = "the simple present tense"
            labels.append("the present continuous tense")
        classes: dict[str, list[str]] = {lb: [] for lb in labels}
        for subj, row in zip(subs, rows, strict=True):
            for i, lb in enumerate(labels):
                classes[lb].append(f"{subj} {row[i if i < 3 else 3]}.")
        # Members must be unique across labels; the subject/row pairs make them so.
        return mc_which_is(
            rng, "Which sentence is in {label}?", classes,
            glosses={
                "the present tense": "it tells what happens now or usually",
                "the simple present tense": "it tells what happens now or usually",
                "the past tense": "it tells what already happened",
                "the future tense": "it tells what will happen later",
                "the present continuous tense": "is/are + -ing tells what is happening right now",
            },
            concept_name="VERB TENSE",
        )
    return gen


# (subject, is_singular, (singular verb, plural verb), rest of the sentence). Each
# subject carries its OWN ending, so the one agreeing sentence also makes sense: a
# shared ending table once produced "correct" answers like "Flowers in the vase play
# cricket on Saturdays", which a careful child would rightly call wrong. No quantifier
# heads ("a bunch of", "a lot of"): those take plural agreement in standard English.
_AGREE_FRAMES: dict[int, list[tuple[str, bool, tuple[str, str], str]]] = {
    5: [
        ("The dog", True, ("is", "are"), "asleep in the sun"),
        ("My brother", True, ("plays", "play"), "cricket on Saturdays"),
        ("Each student", True, ("has", "have"), "a library card"),
        ("The teacher", True, ("was", "were"), "late for school"),
        ("The dogs", False, ("is", "are"), "asleep in the sun"),
        ("My brothers", False, ("goes", "go"), "to the beach every summer"),
        ("Many students", False, ("does", "do"), "their homework after dinner"),
        ("The teachers", False, ("was", "were"), "at a meeting"),
        ("My sister", True, ("likes", "like"), "reading comics"),
        ("The bus", True, ("leaves", "leave"), "at eight o'clock"),
        ("The children", False, ("plays", "play"), "in the park after school"),
        ("My friends", False, ("has", "have"), "a new puppy"),
    ],
    7: [
        ("The box of pencils", True, ("is", "are"), "on the desk"),
        ("The jar of marbles", True, ("was", "were"), "on the top shelf"),
        ("Everyone in the class", True, ("has", "have"), "a library card"),
        ("The list of names", True, ("goes", "go"), "on the noticeboard"),
        ("The boxes of pencils", False, ("is", "are"), "on the desk"),
        ("The flowers in the vase", False, ("needs", "need"), "fresh water"),
        ("Both of the answers", False, ("was", "were"), "correct"),
        ("The names on the list", False, ("does", "do"), "not match the roll"),
        ("The bag of apples", True, ("is", "are"), "too heavy to lift"),
        ("Each of the players", True, ("has", "have"), "a water bottle"),
        ("The keys to the shed", False, ("is", "are"), "on the hook"),
        ("The students in the library", False, ("was", "were"), "very quiet"),
    ],
}


def gen_subject_verb_agreement(year: int) -> GenFn:
    frames = _AGREE_FRAMES[5 if year < 7 else 7]

    def gen(rng: random.Random):
        picks = rng.sample(frames, 4)
        right_i = rng.randrange(4)
        options = []
        for i, (subj, is_sing, (sg, pl), rest) in enumerate(picks):
            agree = i == right_i
            verb = sg if is_sing == agree else pl
            options.append(f"{subj} {verb} {rest}.")
        return _mc("Which sentence is correct?", options, right_i)
    return gen


# ───────────────────────── Reading: passage + question (NEW, original passages) ─────────────────────────

# One shuffled "deck" of question indexes per (session rng, year, skill). The app's no-repeat
# window re-rolls up to 8 times, which cannot find the one unseen question when a node's pool
# is only 5-12 questions. Dealing from a deck guarantees every question is seen before any
# repeats, and at a reshuffle the most recently served questions go to the back.
_DECKS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_RECENT_KEPT = 8


def _deal(rng: random.Random, key: tuple, pool: list):
    state = _DECKS.setdefault(rng, {}).setdefault(key, {"deck": [], "served": []})
    if not state["deck"]:
        order = list(range(len(pool)))
        rng.shuffle(order)
        k = min(len(pool) // 2, _RECENT_KEPT)
        recent = set(state["served"][-k:]) if k else set()
        order = [i for i in order if i not in recent] + [i for i in order if i in recent]
        state["deck"] = order[::-1]  # pop() deals from the front of `order`
    i = state["deck"].pop()
    state["served"] = (state["served"] + [i])[-_RECENT_KEPT:]
    return pool[i]


def make_reading_gen(year: int, skill: str) -> GenFn:
    """One reading question about one passage. The passage is part of the question text, so
    every (passage, question) pair is its own question to the no-repeat window.

    The authored choice order is shuffled each draw (authors put the answer anywhere), and the
    explanation card names the question, quotes the evidence from the text and names the answer."""
    def gen(rng: random.Random):
        pool = questions_for(year, skill)
        if not pool:
            raise LookupError(f"no Year {year} reading questions for skill {skill!r}")
        passage, q = _deal(rng, (year, skill), pool)
        right = q["choices"][ord(q["answer"]) - 65]
        options = list(q["choices"])
        rng.shuffle(options)
        # Plain-text title line: the app turns "**x**" into an exponent "^x^", so no bold markers.
        stem = f"{passage['title']}\n\n{passage['body'].strip()}\n\n{q['stem'].strip()}"
        # The question line makes the card self-contained: Help hands a SIBLING's card to the
        # tutor as the worked example, and without it there was no question to work through.
        card = ("READING", f"Question: {q['stem'].strip()}",
                f'The text says: "{q["evidence"].strip()}"', f"Answer: {right}")
        return _mc(stem, options, options.index(right), card)
    gen.passage_based = True  # type: ignore[attr-defined]  # the answer is in the text by design
    gen.deals_own_deck = True  # type: ignore[attr-defined]  # see _deal; itemgen skips the re-roll window
    return gen


def _reading_source(year: int) -> dict[str, GenFn]:
    return {f"nap{year}r_{skill}": make_reading_gen(year, skill) for skill in SKILLS_BY_YEAR[year]}


# ───────────────────────────── Registry: node id -> generator ─────────────────────────────

_J = _jm
_Z = _en


NAPLAN_Y3_NUMERACY: dict[str, GenFn] = {
    "nap3n_place_value": _au.gen_place_value_3digit,
    "nap3n_addition": gen_add_march_y3,
    "nap3n_subtraction": gen_sub_march_y3,
    "nap3n_mult_facts": _au.gen_mult_facts_3_4_5_10,
    "nap3n_division": _au._gen_whole_number_division,
    "nap3n_unit_fractions": gen_unit_fractions_y3,
    "nap3n_add_regroup": _au.gen_add_within_1000,
    "nap3n_sub_regroup": _au.gen_sub_within_1000,
    "nap3n_chance": _J.gen_chance_words,
    "nap3n_money": _J.gen_money_change,
    "nap3n_pattern": _J.gen_number_pattern_add,
    "nap3n_elapsed_time": gen_elapsed_time_y3,
    "nap3n_perimeter": _J.gen_perimeter_count,
    "nap3n_shapes_3d": _J.gen_shape_3d,
    "nap3n_picture_graph": _J.gen_picture_graph,
    "nap3n_column_graph": gen_column_graph_read(3),
    "nap3n_time_oclock": _J.gen_time_oclock,
    "nap3n_length_compare": _J.gen_length_compare,
}

NAPLAN_Y5_NUMERACY: dict[str, GenFn] = {
    "nap5n_decimal_place_value": _au.gen_decimal_place_value,
    "nap5n_add_sub_decimals": _au.gen_add_sub_decimals,
    "nap5n_mult_facts": _au.gen_mult_facts_to_10x10,
    "nap5n_division_whole": gen_division_whole,
    "nap5n_division_remainder": _au.gen_division_remainder_as_fraction,
    "nap5n_hundredths": gen_hundredths,
    "nap5n_chance": gen_chance_fraction,
    "nap5n_equiv_fractions": _au._gen_equivalent_fractions,
    "nap5n_fraction_of_amount": gen_fraction_of_amount,
    "nap5n_percent": _au.gen_percentage_of_quantity,
    "nap5n_sequence": _J.gen_sequence_rule,
    "nap5n_perimeter": _J.gen_perimeter_formula_y5,
    "nap5n_area_squares": _J.gen_area_count_squares,
    "nap5n_unit_convert": gen_metric_conversion(5),
    "nap5n_24h_time": gen_24h_time,
    "nap5n_angles": _J.gen_angle_degrees,
    "nap5n_grid": _J.gen_grid_move,
    "nap5n_column_graph": gen_column_graph_read(5),
    "nap5n_mode": gen_mode,
}

NAPLAN_Y7_NUMERACY: dict[str, GenFn] = {
    "nap7n_integers": _au.gen_integers_add_sub,
    "nap7n_order_ops": _au.gen_order_of_ops_negatives,
    "nap7n_fractions": _au.gen_unlike_denom_fractions,
    "nap7n_mult_decimals": _au.gen_mult_decimal_by_decimal,
    "nap7n_frac_dec": _au.gen_fraction_decimal_equiv,
    "nap7n_discount": gen_discount,
    "nap7n_best_buy": AU_ESSENTIAL_Y11_GENERATORS["au11e_best_buy"],
    "nap7n_ratio": gen_ratio_share(7),
    "nap7n_equations": _au.gen_one_step_equations,
    "nap7n_equations_times": gen_equations_times,
    "nap7n_area_rectangle": gen_area_rectangle,
    "nap7n_area_triangle": _J.gen_area_triangle,
    "nap7n_volume": _J.gen_volume_prism,
    "nap7n_unit_convert": gen_metric_conversion(7),
    "nap7n_angles": _J.gen_angles_straight_line,
    "nap7n_quadrant": _J.gen_quadrant,
    "nap7n_median": _J.gen_median_odd,
    "nap7n_probability": _J.gen_probability_decimal,
}

NAPLAN_Y9_NUMERACY: dict[str, GenFn] = {
    "nap9n_expressions": _au.gen_word_to_expression,
    "nap9n_combine": _au.gen_combine_expressions,
    "nap9n_two_step": _au.gen_two_step_equations,
    "nap9n_index_numeric": gen_index_numeric,
    "nap9n_index_laws": gen_index_laws,
    "nap9n_equations_both": gen_equations_both_sides,
    "nap9n_mean_score": gen_mean_new_score,
    "nap9n_triangle_prism": gen_triangular_prism,
    "nap9n_map_scale": gen_map_scale,
    "nap9n_neg_mult": _au.gen_negative_multiplication,
    "nap9n_squares": _au.gen_squares,
    "nap9n_div_decimals": _au.gen_div_decimal_by_decimal,
    "nap9n_percent_change": _au.gen_percentage_change,
    "nap9n_simple_interest": _J.gen_simple_interest_y9,
    "nap9n_ratio": gen_ratio_share(9),
    "nap9n_speed": AU_ESSENTIAL_Y12_GENERATORS["au12e_speed_distance_time"],
    "nap9n_pythagoras": AU_GENERAL_Y11_GENERATORS["au11g_pythagoras"],
    "nap9n_volume": _J.gen_volume_prism,
    "nap9n_scale_factor": _J.gen_scale_factor,
    "nap9n_scatter": _J.gen_scatter_trend_y9,
    "nap9n_range": _J.gen_range_data,
    "nap9n_two_stage": _J.gen_two_stage_probability,
}

NAPLAN_Y3_CONVENTIONS: dict[str, GenFn] = {
    "nap3c_spelling": gen_spelling_choice(3),
    "nap3c_proofread": gen_proofread_choice(3),
    "nap3c_spelltype": gen_proofread_typed(3),
    "nap3c_homophones": _Z.gen_homophones_y3,
    "nap3c_sentence_punct": gen_sentence_punctuation(3),
    "nap3c_speech_marks": _jen.gen_speech_marks,
    "nap3c_contractions": _Z.gen_contractions_y4,
    "nap3c_verb_tense": gen_verb_tense(3),
    "nap3c_comparatives": gen_comparing_words,
}

NAPLAN_Y5_CONVENTIONS: dict[str, GenFn] = {
    "nap5c_spelling": gen_spelling_choice(5),
    "nap5c_proofread": gen_proofread_choice(5),
    "nap5c_spelltype": gen_proofread_typed(5),
    "nap5c_commas": _jen.gen_commas,
    "nap5c_proper_nouns": _Z.gen_common_proper_nouns_y4,
    "nap5c_word_classes": _Z.gen_word_classes_advanced_y5,
    "nap5c_conjunctions": _Z.gen_word_classes_conj_prep_y6,
    "nap5c_verb_tense": gen_verb_tense(5),
    "nap5c_agreement": gen_subject_verb_agreement(5),
}

NAPLAN_Y7_CONVENTIONS: dict[str, GenFn] = {
    "nap7c_spelling": gen_spelling_choice(7),
    "nap7c_proofread": gen_proofread_choice(7),
    "nap7c_spelltype": gen_proofread_typed(7),
    "nap7c_apostrophes": _jen.gen_apostrophes,
    "nap7c_commas": _jen.gen_commas,
    "nap7c_punctuation_marks": gen_punct_marks_y7,
    "nap7c_clauses": _Z.gen_clauses_y8,
    "nap7c_formal": _Z.gen_formal_informal_y7,
    "nap7c_agreement": gen_subject_verb_agreement(7),
}

NAPLAN_Y9_CONVENTIONS: dict[str, GenFn] = {
    "nap9c_spelling": gen_spelling_choice(9),
    "nap9c_proofread": gen_proofread_choice(9),
    "nap9c_spelltype": gen_proofread_typed(9),
    "nap9c_sentence_types": _Z.gen_sentence_types_y9,
    "nap9c_clauses": _Z.gen_clauses_y8,
    "nap9c_adverbials": _Z.gen_adverbial_phrases_y8,
    "nap9c_nominalisation": _Z.gen_nominalisation_y9,
    "nap9c_modality": _Z.gen_modality_y9,
    "nap9c_cohesion": _Z.gen_cohesion_y10,
    "nap9c_apostrophes": _jen.gen_apostrophes,
    "nap9c_active_passive": _Z.gen_active_passive_y7,
    "nap9c_punctuation_marks": gen_punct_marks_y9,
}

NAPLAN_Y3_READING = _reading_source(3)
NAPLAN_Y5_READING = _reading_source(5)
NAPLAN_Y7_READING = _reading_source(7)
NAPLAN_Y9_READING = _reading_source(9)

# Skills that are this year's content but not usually taught by the March test (or that the
# official descriptions place in the top band). Practice keeps them; in a timed test they
# appear only in the harder sets.
STRETCH_NODES: frozenset[str] = frozenset({
    "nap3n_elapsed_time", "nap3n_perimeter", "nap3n_picture_graph", "nap3n_add_regroup", "nap3n_sub_regroup",
    "nap5n_add_sub_decimals", "nap5n_division_remainder", "nap5n_percent", "nap5n_unit_convert",
    "nap5n_24h_time", "nap5n_hundredths",
    "nap7n_mult_decimals", "nap7n_ratio", "nap7n_area_triangle", "nap7n_volume", "nap7n_median",
    # Pythagoras (AC9M8M06) is Year 8 content, so at level by the check; it is here so Year 9's
    # harder sets have a third skill until harder Year 9 variants exist. Scatterplots are Year 10
    # content (AC9M10ST02). Two-stage chance (Year 8) is NOT here: it is Year 9's only
    # probability skill, and probability is 5-10% of the test.
    "nap9n_index_laws", "nap9n_scatter", "nap9n_pythagoras", "nap9n_equations_both", "nap9n_triangle_prism",
})

# In practice but never in a timed test: NAPLAN does not assess probability in Year 3.
EXAM_EXCLUDED_NODES: frozenset[str] = frozenset({"nap3n_chance"})
# Above the year (scatterplots are Year 10): only in the very hardest set.
HARDEST_ONLY_NODES: frozenset[str] = frozenset({"nap9n_scatter"})

NAPLAN_ITEM_SOURCES: dict[str, dict[str, GenFn]] = {
    "naplan_y3_numeracy": NAPLAN_Y3_NUMERACY,
    "naplan_y5_numeracy": NAPLAN_Y5_NUMERACY,
    "naplan_y7_numeracy": NAPLAN_Y7_NUMERACY,
    "naplan_y9_numeracy": NAPLAN_Y9_NUMERACY,
    "naplan_y3_conventions": NAPLAN_Y3_CONVENTIONS,
    "naplan_y5_conventions": NAPLAN_Y5_CONVENTIONS,
    "naplan_y7_conventions": NAPLAN_Y7_CONVENTIONS,
    "naplan_y9_conventions": NAPLAN_Y9_CONVENTIONS,
    "naplan_y3_reading": NAPLAN_Y3_READING,
    "naplan_y5_reading": NAPLAN_Y5_READING,
    "naplan_y7_reading": NAPLAN_Y7_READING,
    "naplan_y9_reading": NAPLAN_Y9_READING,
}
