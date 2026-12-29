"""NAPLAN-style reading passages: schema, loader and validator.

Each passage is one YAML file under curriculum/itembank/naplan_reading/y{N}/ (that directory
ships in packaged builds with the rest of curriculum/itembank/). Passages and questions are
ORIGINAL, Mentar-authored: ACARA owns the real NAPLAN reading magazines and questions
(docs/CONTENT_LICENSES.md section 2c). Facts in information texts must be simple and well
established, because a child will believe them.

This module has no dependency on the generators; naplan_items.make_reading_gen builds the
practice items from what is loaded here, and scripts/check_naplan_reading.py prints the
validation report an author works against.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from functools import cache
from pathlib import Path

import yaml

from mentar.paths import bundle_root

SCHEMA = "naplan-reading/1"
YEARS = (3, 5, 7, 9)
TEXT_TYPES = {"narrative", "information", "persuasive", "poetry", "procedural"}
DIFFICULTIES = ("C", "B", "A", "E", "D", "F")
SKILLS = ("find_info", "inference", "main_idea", "vocab", "purpose", "structure",
          "language", "persuasive", "compare")

# Skill nodes per year (the practice pack has one node per skill).
_BASE = ("find_info", "inference", "main_idea", "vocab", "purpose", "structure")
SKILLS_BY_YEAR = {
    3: _BASE,
    5: (*_BASE, "language"),
    7: (*_BASE, "language", "persuasive"),
    9: (*_BASE, "language", "persuasive", "compare"),
}

# Word-count bands per difficulty (the plan's targets; validated with +-20% slack).
WORD_BANDS = {
    3: {"C": (80, 120), "B": (100, 150), "A": (150, 200), "E": (180, 250), "D": (200, 280), "F": (250, 320)},
    5: {"C": (150, 200), "B": (180, 250), "A": (250, 320), "E": (280, 380), "D": (320, 420), "F": (380, 480)},
    7: {"C": (220, 300), "B": (280, 380), "A": (350, 480), "E": (420, 550), "D": (480, 620), "F": (550, 700)},
    9: {"C": (300, 400), "B": (380, 480), "A": (450, 600), "E": (520, 680), "D": (600, 750), "F": (650, 850)},
}
# Practice shows one passage with one question, so texts longer than this are kept for exam mode.
PRACTICE_MAX_WORDS = {3: 220, 5: 340, 7: 480, 9: 620}
# Bank minimums: enough questions per skill that a practice session does not run dry.
MIN_QUESTIONS_PER_SKILL = 4
MIN_PASSAGES_PER_YEAR = 6

_BRANDING = re.compile(r"\b(acara|naplan|nap\.edu)\b", re.I)


def reading_dir() -> Path:
    return bundle_root() / "curriculum" / "itembank" / "naplan_reading"


def count_words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'’\-]*", text))


def _norm(s: str) -> str:
    """Whitespace- and quote-insensitive form, so a line-wrapped YAML body still matches evidence."""
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


def _plain(s: str) -> str:
    """_norm without punctuation: 'Four.' and 'four' are the same choice to a child."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", _norm(s))).strip()


def validate_passage(p: dict, year: int, source: str = "") -> list[str]:
    """Every rule a passage must meet. Returns a list of problems (empty = valid)."""
    where = source or str(p.get("id", "?"))
    errs: list[str] = []

    def bad(msg: str) -> None:
        errs.append(f"{where}: {msg}")

    if p.get("schema") != SCHEMA:
        bad(f"schema must be {SCHEMA!r}")
    if not isinstance(p.get("id"), str) or not re.fullmatch(r"y\d-[a-z]+-[a-z0-9\-]+", p.get("id", "")):
        bad("id must look like 'y5-info-bats-01'")
    elif not p["id"].startswith(f"y{year}-"):
        bad(f"id must start with y{year}-")
    if p.get("year") != year:
        bad(f"year must be {year}")
    if p.get("text_type") not in TEXT_TYPES:
        bad(f"text_type must be one of {sorted(TEXT_TYPES)}")
    if p.get("difficulty") not in DIFFICULTIES:
        bad(f"difficulty must be one of {DIFFICULTIES}")
    if p.get("provenance") != "original":
        bad("provenance must be 'original'")
    try:
        created = date.fromisoformat(str(p.get("created")))
    except ValueError:
        bad("created must be a date like 2026-12-29")
    else:
        # A day of slack: a passage dated today in Australia (UTC+10/+11) is still
        # "tomorrow" to a UTC CI runner for most of the Australian day.
        if created > date.today() + timedelta(days=1):
            bad(f"created {created} is in the future")
    for key in ("title", "body", "author"):
        if not isinstance(p.get(key), str) or not p[key].strip():
            bad(f"missing {key}")
    body = p.get("body") if isinstance(p.get("body"), str) else ""
    title = p.get("title") if isinstance(p.get("title"), str) else ""
    for label, text in (("title", title), ("body", body)):
        if _BRANDING.search(text):
            bad(f"{label} mentions NAPLAN/ACARA branding")
    if "*" in body or "`" in body or "\n#" in body:
        bad("body must be plain text (no markdown characters like * ` #)")
    words = count_words(body)
    stated = p.get("word_count")
    if not isinstance(stated, int) or abs(words - stated) > max(5, 0.05 * words):
        bad(f"word_count {stated!r} does not match the body's {words} words (within 5%)")
    if p.get("difficulty") in DIFFICULTIES and year in WORD_BANDS:
        lo, hi = WORD_BANDS[year][p["difficulty"]]
        if not (lo * 0.8 <= words <= hi * 1.2):
            bad(f"{words} words is outside the Year {year} '{p['difficulty']}' band {lo}-{hi} (+-20%)")
    if words > PRACTICE_MAX_WORDS[year]:
        bad(f"{words} words exceeds the Year {year} practice maximum {PRACTICE_MAX_WORDS[year]}")
    if p.get("text_type") != "poetry" and "\n\n" not in body.strip():
        bad("a prose passage needs paragraph breaks (blank lines)")

    qs = p.get("questions")
    if not isinstance(qs, list) or not 3 <= len(qs) <= 5:
        bad("needs 3 to 5 questions")
        return errs
    allowed = set(SKILLS_BY_YEAR[year])
    ids, stems = set(), set()
    nbody = _norm(body)
    skills = []
    for q in qs:
        qid = str(q.get("id", "?")) if isinstance(q, dict) else "?"
        qwhere = f"{where}/{qid}"
        if not isinstance(q, dict):
            bad("a question is not a mapping")
            continue
        if qid in ids:
            errs.append(f"{qwhere}: duplicate question id")
        ids.add(qid)
        if q.get("kind") != "mc":
            errs.append(f"{qwhere}: kind must be 'mc' in this phase")
        skill = q.get("skill")
        skills.append(skill)
        if skill not in allowed:
            errs.append(f"{qwhere}: skill {skill!r} not allowed in Year {year} (allowed: {sorted(allowed)})")
        stem = q.get("stem")
        if not isinstance(stem, str) or not stem.strip().endswith(("?", ".", ":")):
            errs.append(f"{qwhere}: stem must be a question or instruction sentence")
        elif stem in stems:
            errs.append(f"{qwhere}: duplicate stem in this passage")
        stems.add(stem)
        ch = q.get("choices")
        if isinstance(ch, list) and any(not isinstance(c, str) for c in ch):
            # YAML turns a bare 4 or yes/no into a number or a bool; quote every choice.
            errs.append(f"{qwhere}: every choice must be text (quote numbers and yes/no in YAML)")
            continue
        if not isinstance(ch, list) or len(ch) != 4 or len({_plain(c) for c in ch}) != 4 \
                or any(not c.strip() for c in ch):
            errs.append(f"{qwhere}: needs exactly 4 distinct non-empty choices")
            continue
        if q.get("answer") not in ("A", "B", "C", "D"):
            errs.append(f"{qwhere}: answer must be A, B, C or D")
        ev = q.get("evidence")
        if not isinstance(ev, str) or not ev.strip():
            errs.append(f"{qwhere}: missing evidence")
        elif _norm(ev) not in nbody:
            errs.append(f"{qwhere}: evidence is not a verbatim part of the body: {ev!r}")
        elif count_words(ev) < 2:
            errs.append(f"{qwhere}: evidence is too short to show why the answer is right: {ev!r}")
        if isinstance(stem, str) and any(_norm(c) == _norm(stem) for c in ch):
            errs.append(f"{qwhere}: a choice repeats the stem")
        elif isinstance(stem, str):
            pstem = f" {_plain(stem)} "
            for c in ch:
                if count_words(c) >= 2 and f" {_plain(c)} " in pstem:
                    errs.append(f"{qwhere}: choice {c!r} appears word-for-word in the stem (gives it away)")
        if skill == "compare" and not ("Text A" in body and "Text B" in body):
            errs.append(f"{qwhere}: a compare question needs a body with Text A and Text B")
    if "find_info" not in skills:
        bad("needs at least one find_info question")
    if "inference" not in skills:
        bad("needs at least one inference question")
    if skills.count("vocab") > 1:
        bad("at most one vocab question per passage")
    return errs


@cache
def load_passages(year: int) -> tuple[dict, ...]:
    """Parse every passage file for one year (validation is separate: see validate_bank).

    Raises RuntimeError naming the file when one is not YAML or not a mapping."""
    d = reading_dir() / f"y{year}"
    out = []
    for path in sorted(d.glob("*.yaml")) if d.is_dir() else []:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise RuntimeError(f"reading passage {path} is not valid YAML: {exc}") from exc
        if not isinstance(data, dict):
            # Skipping it silently hid the file from validate_bank, which then never named it.
            raise RuntimeError(f"reading passage {path} is not a mapping of passage fields "
                               f"(got {type(data).__name__})")
        data["_source"] = f"y{year}/{path.name}"
        out.append(data)
    return tuple(out)


def _questions(p: dict) -> list[dict]:
    """A passage's questions that are mappings (validate_passage reports the rest)."""
    qs = p.get("questions")
    return [q for q in qs if isinstance(q, dict)] if isinstance(qs, list) else []


def validate_bank(year: int) -> list[str]:
    """All passage problems for one year plus bank-level rules (unique ids, coverage)."""
    errs: list[str] = []
    try:
        passages = load_passages(year)
    except RuntimeError as exc:
        return [str(exc)]
    seen: set[str] = set()
    per_skill = {s: 0 for s in SKILLS_BY_YEAR[year]}
    for p in passages:
        errs += validate_passage(p, year, p["_source"])
        pid = str(p.get("id"))
        if pid in seen:
            errs.append(f"{p['_source']}: duplicate passage id {pid!r}")
        seen.add(pid)
        for q in _questions(p):
            if q.get("skill") in per_skill:
                per_skill[q["skill"]] += 1
    if len(passages) < MIN_PASSAGES_PER_YEAR:
        errs.append(f"Year {year}: {len(passages)} passages, need at least {MIN_PASSAGES_PER_YEAR}")
    for skill, n in per_skill.items():
        if n < MIN_QUESTIONS_PER_SKILL:
            errs.append(f"Year {year}: skill {skill} has {n} questions, need at least {MIN_QUESTIONS_PER_SKILL}")
    return errs


def questions_for(year: int, skill: str) -> list[tuple[dict, dict]]:
    """(passage, question) pairs usable for practice: right skill, within the practice length."""
    out = []
    for p in load_passages(year):
        body = p.get("body")
        if not isinstance(body, str) or count_words(body) > PRACTICE_MAX_WORDS[year]:
            continue
        out += [(p, q) for q in _questions(p) if q.get("skill") == skill]
    return out


def runtime_problems(year: int) -> list[str]:
    """What the app checks before it serves a reading pack: only what make_reading_gen needs
    to build a question without crashing, plus at least one practice question per skill.

    Deliberately NOT validate_bank. The authoring rules (word bands, giveaways, branding, the
    created date) are enforced on the shipped bank by tests/CI and by
    scripts/check_naplan_reading.py; at startup they would only add ways to brick a family's
    app -- the date rule alone depends on the machine's clock and time zone.
    """
    try:
        passages = load_passages(year)
    except RuntimeError as exc:
        return [str(exc)]
    errs: list[str] = []
    for p in passages:
        where = p["_source"]
        for key in ("title", "body"):
            if not isinstance(p.get(key), str) or not p[key].strip():
                errs.append(f"{where}: missing {key}")
        qs = p.get("questions")
        if not isinstance(qs, list) or len(_questions(p)) != len(qs):
            errs.append(f"{where}: questions must be a list of mappings")
        for q in _questions(p):
            qwhere = f"{where}/{q.get('id', '?')}"
            ch = q.get("choices")
            if not (isinstance(ch, list) and len(ch) == 4 and all(isinstance(c, str) for c in ch)):
                errs.append(f"{qwhere}: needs exactly 4 text choices")
            if q.get("answer") not in ("A", "B", "C", "D"):
                errs.append(f"{qwhere}: answer must be A, B, C or D")
            for key in ("stem", "evidence"):
                if not isinstance(q.get(key), str) or not q[key].strip():
                    errs.append(f"{qwhere}: missing {key}")
    for skill in SKILLS_BY_YEAR[year]:
        if not errs and not questions_for(year, skill):
            errs.append(f"Year {year}: no practice question for skill {skill}")
    return errs
