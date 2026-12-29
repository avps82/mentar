"""Every number the exam mode assumes, in one place.

Durations follow published NAPLAN online timings (sources disagree on a few; see
docs/design/naplan_practice.md). Question counts, routing cut scores and band thresholds are
NOT published by ACARA: they are Mentar's assumptions, kept as data so they can change.
"""

from __future__ import annotations

YEARS = (3, 5, 7, 9)
DOMAINS = ("numeracy", "reading")  # conventions (needs dictation) and writing come later

# Minutes per section. Years 7 and 9 numeracy: a non-calculator part, then a calculator part.
MINUTES = {
    ("numeracy", 3): 45, ("numeracy", 5): 50,
    ("noncalc", 7): 10, ("noncalc", 9): 10, ("calc", 7): 55, ("calc", 9): 55,
    ("reading", 3): 45, ("reading", 5): 50, ("reading", 7): 65, ("reading", 9): 65,
}

# Questions per numeracy testlet. Reading testlets are two passages with all their questions,
# which is shorter than the real test (the passage bank is small) -- said on the intro screen.
NUMERACY_ITEMS = {3: 12, 5: 14, 7: 16, 9: 16}
NONCALC_ITEMS = 8
PASSAGES_PER_TESTLET = 2
STAGES = 3

# (stage just completed, testlet code) -> [(minimum fraction correct, next code), ...].
# First match wins. C is the easiest testlet; D and F are the hardest.
ROUTING = {
    (1, "A"): [(0.75, "D"), (0.45, "B"), (0.0, "C")],
    (2, "D"): [(0.65, "F"), (0.0, "E")],
    (2, "B"): [(0.70, "E"), (0.0, "C")],
    (2, "C"): [(0.60, "B"), (0.0, "C")],
}

# The level comes mainly from the share of questions correct. Reaching harder or easier sets
# nudges it: the average of these over the second and third sets is added to that share.
PATH_NUDGE = {"C": -0.10, "B": 0.0, "E": 0.05, "D": 0.05, "F": 0.10}
BANDS = ((0.75, "Exceeding"), (0.50, "Strong"), (0.30, "Developing"), (0.0, "Needs additional support"))

GRACE_SECONDS = 3          # late answers accepted this long after the deadline
HEARTBEAT_SECONDS = 20
CRASH_GAP_SECONDS = 60     # silence longer than this (with a heartbeat running) is a closed window
MAX_CRASH_CREDIT_SECONDS = 20 * 60
