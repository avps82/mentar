"""Question styles the real test has that practice does not: put-in-order, click-a-word,
and the writing task. All original, Mentar-authored.
"""

from __future__ import annotations

import random
from fractions import Fraction

from mentar.naplan.items import ExamItem

# ── put in order (numeracy) ──────────────────────────────────────────────────

def _values(year: int, rng: random.Random) -> list[tuple[str, Fraction]]:
    if year == 3:
        return [(str(v), Fraction(v)) for v in rng.sample(range(102, 989), 4)]
    if year == 5:
        return [(f"{v / 10:.1f}", Fraction(v, 10)) for v in rng.sample(range(2, 99), 4)]
    if year == 7:
        return [(str(v), Fraction(v)) for v in rng.sample(range(-15, 16), 4)]
    pool = [("1/2", Fraction(1, 2)), ("0.45", Fraction(45, 100)), ("60%", Fraction(3, 5)), ("2/5", Fraction(2, 5)),
            ("0.7", Fraction(7, 10)), ("3/4", Fraction(3, 4)), ("35%", Fraction(7, 20)), ("5/8", Fraction(5, 8)),
            ("0.08", Fraction(8, 100)), ("1/3", Fraction(1, 3))]
    return rng.sample(pool, 4)


_ORDER_NODE = {3: "nap3n_place_value", 5: "nap5n_decimal_place_value", 7: "nap7n_integers",
               9: "nap9n_index_numeric"}


def order_item(year: int, rng: random.Random, uid: str) -> ExamItem:
    values = _values(year, rng)
    largest = rng.random() < 0.3
    answer = [text for text, _ in sorted(values, key=lambda v: v[1], reverse=largest)]
    while [text for text, _ in values] == answer:  # nothing to move would be left blank
        rng.shuffle(values)
    shown = [text for text, _ in values]
    way = "largest to smallest" if largest else "smallest to largest"
    return ExamItem(uid=uid, kind="order", stem=f"Put these numbers in order from {way}.",
                    answer="|".join(answer), answer_type="order", checker="order",
                    group="Number", node=_ORDER_NODE[year], choices=tuple(shown))


# ── click a word (grammar) ───────────────────────────────────────────────────
# (what to find, sentence, the one word) -- each sentence has exactly one of that class, and
# is punctuated as it should be: this is a grammar and punctuation test.

_WORDS = {
    3: [("the verb (the doing word)", "The small dog barked loudly.", "barked"),
        ("the verb (the doing word)", "My sister paints a big picture.", "paints"),
        ("the adjective (the describing word)", "We saw a tall tree.", "tall"),
        ("the adjective (the describing word)", "The soup is very hot.", "hot"),
        ("the naming word for a person", "The teacher opened the door.", "teacher"),
        ("the word that joins the two ideas", "I was tired but I kept walking.", "but")],
    5: [("the adverb", "The children waited patiently near the gate.", "patiently"),
        ("the adverb", "The old train slowly left the station.", "slowly"),
        ("the pronoun", "Priya said that she would bring the map.", "she"),
        ("the preposition", "The cat hid under our wooden table.", "under"),
        ("the conjunction", "Ben stayed inside because the wind was strong.", "because"),
        ("the proper noun", "Every summer we visit Hobart by ferry.", "Hobart")],
    7: [("the relative pronoun", "The scientist who spoke first answered every question.", "who"),
        ("the word that shows HIGH modality", "All visitors must sign the book at the desk.", "must"),
        ("the word that shows LOW modality", "The storm might reach the coast by evening.", "might"),
        ("the subordinating conjunction", "Although the path was steep, they reached the top.", "Although"),
        ("the adverb", "The committee carefully considered each of the plans.", "carefully"),
        ("the abstract noun", "Her patience helped the whole team finish.", "patience")],
    9: [("the nominalisation (an action turned into a noun)", "The discovery changed how people farmed the land.", "discovery"),
        ("the nominalisation (an action turned into a noun)", "Their refusal surprised everyone in the room.", "refusal"),
        ("the connective that shows contrast", "The plan was cheap; however, it was slow.", "however"),
        ("the word that shows evaluation (the writer's judgement)", "The council made a reckless choice about the park.", "reckless"),
        ("the word that signals a result", "The river rose; therefore, the road was closed.", "therefore"),
        ("the word that shows HEDGING (the writer is not certain)", "This pattern possibly explains the change.", "possibly")],
}


_WORD_NODE = {3: "nap3c_verb_tense", 5: "nap5c_word_classes", 7: "nap7c_clauses", 9: "nap9c_nominalisation"}


def word_item(year: int, rng: random.Random, seen: set[str], uid: str) -> ExamItem | None:
    rows = [r for r in _WORDS[year] if f"p:{r[1]}" not in seen]
    if not rows:
        return None
    what, sentence, word = rng.choice(rows)
    seen.add(f"p:{sentence}")
    tokens = sentence.split()  # shown with their punctuation; the word is found without it
    at = [n for n, token in enumerate(tokens) if token.strip(",.;:!?") == word]
    return ExamItem(uid=uid, kind="pick_word", stem=f"Choose {what} in this sentence.",
                    answer=str(at[0]), answer_type="pick_word", checker="pick_word",
                    group="grammar and punctuation", node=_WORD_NODE[year], choices=tuple(tokens))


# ── writing ──────────────────────────────────────────────────────────────────
# (title, the task). Years 3 and 5 share one list, Years 7 and 9 another.

_NARRATIVE = {
    "junior": [("The open gate", "A gate that is always locked is open one morning. Write a story about what happens."),
               ("Lost and found", "Someone finds something that does not belong to them. Write a story about it."),
               ("The quiet machine", "A machine in the shed starts to hum. Write a story about it."),
               ("A very long walk", "A short walk turns into a long one. Write a story about that day."),
               ("The new neighbour", "Somebody new moves in next door and brings an unusual box. Write a story."),
               ("Night lights", "The lights of the town go out, all at once. Write a story about that night.")],
    "senior": [("The last message", "A message arrives long after it was sent. Write a narrative about what follows."),
               ("Borrowed", "A character borrows something and cannot give it back in the same state. Write a narrative."),
               ("The other map", "Two maps of the same place do not agree. Write a narrative."),
               ("After the announcement", "An announcement changes an ordinary afternoon. Write a narrative."),
               ("What was left behind", "A room is emptied and one thing remains. Write a narrative."),
               ("The second attempt", "A character tries again at something they once gave up. Write a narrative.")],
}
_PERSUASIVE = {
    "junior": [("Longer lunch", "Should the lunch break at school be longer? Write to persuade your reader."),
               ("A class pet", "Should every class have a pet? Write to persuade your reader."),
               ("Trees in the yard", "Should your school plant more trees? Write to persuade your reader."),
               ("Homework", "Should children have homework on weekends? Write to persuade your reader."),
               ("Walking to school", "Is walking to school a good idea? Write to persuade your reader."),
               ("A new game", "Which game should every school teach? Write to persuade your reader.")],
    "senior": [("Start later", "Should the school day start later? Write to persuade your reader."),
               ("Screens in class", "Should lessons use fewer screens? Write to persuade your reader."),
               ("Learning to cook", "Should every student learn to cook? Write to persuade your reader."),
               ("Public libraries", "Are public libraries still worth paying for? Write to persuade your reader."),
               ("Volunteering", "Should volunteering be part of school? Write to persuade your reader."),
               ("Repair or replace", "Should things be made to be repaired? Write to persuade your reader.")],
}


def writing_item(year: int, rng: random.Random, uid: str) -> ExamItem:
    band = "junior" if year <= 5 else "senior"
    form = rng.choice(["narrative", "persuasive"])  # the child does not choose, as in the real test
    title, task = rng.choice((_NARRATIVE if form == "narrative" else _PERSUASIVE)[band])
    kind_of = "story (narrative)" if form == "narrative" else "persuasive text"
    stem = f"{title}\n\n{task}\n\nYou are writing a {kind_of}. Plan first, then write, then check your work."
    return ExamItem(uid=uid, kind="writing", stem=stem, answer="", answer_type="writing", checker="none",
                    group=form, node="")


def writing_counts(text: str) -> dict:
    words = text.split()
    sentences = [s for s in text.replace("!", ".").replace("?", ".").split(".") if s.strip()]
    paragraphs = [p for p in text.split("\n") if p.strip()]
    return {"words": len(words), "sentences": len(sentences), "paragraphs": len(paragraphs)}


# What a grown-up looks for when reading the writing: a guide, not a score.
MARKING_GUIDE = (
    ("Audience", "Does it keep a reader in mind and hold their interest?"),
    ("Text structure", "Is there a clear beginning, middle and end suited to the kind of text?"),
    ("Ideas", "Are the ideas clear, relevant and developed?"),
    ("Character and setting, or persuasive devices", "A story: do people and places come alive. An argument: are reasons and devices used well."),
    ("Vocabulary", "Are words chosen with care, not only the first ones that came?"),
    ("Cohesion", "Do sentences and ideas link so the reader is never lost?"),
    ("Paragraphing", "Does each paragraph hold one main thing?"),
    ("Sentence structure", "Are sentences complete and varied in length and shape?"),
    ("Punctuation", "Capitals, full stops, commas, speech marks and apostrophes where needed."),
    ("Spelling", "Are common words right, and harder words attempted sensibly?"),
)
