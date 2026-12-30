"""Session FSM controller — wires BKT, fringe, escalation, grounding, prompts.

Spec: docs/SESSION_FSM.md (W6.1); SPEC §12-14; tests: T3.7, T4.x, T5.x.

The controller drives the session state machine.  Call step() repeatedly:
  - pass None for the first call (SESSION_START)
  - pass the child's typed text for every subsequent call
  - inspect TurnResult.done to know when the session ends
  - inspect TurnResult.escalated for the safety-freeze path

Prompt templates are loaded once from prompt_dir; grounding is resolved per turn.
LLM calls are injected via llm_call so the caller controls the backend (llama.cpp /
vLLM / any OpenAI-compatible endpoint).  The controller itself has no network I/O.
"""

from __future__ import annotations

import json
import logging
import random
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mentar.dialogue import persistence

# Card 406: pure-move split of this module. The per-state handler bodies for the
# Help and probe loops live in help_loop.py / probe_loop.py as module-level
# functions taking the controller (self -> ctrl); the class below keeps same-name
# one-line delegating methods so _tick's dispatch and T3.7's AST conformance test
# are untouched. Persistence and the deterministic text guards moved to
# persistence.py / text_cleanup.py and are re-exported here so existing imports
# (tests, web/app.py, tools) keep working.
from mentar.dialogue.fsm_state import FSMState  # noqa: E402
from mentar.dialogue.text_cleanup import (
    _EXAMPLE_ANSWER_HEADING_RE,
    _STUMP_LINE_RE,
    _names_a_live_choice,
    _normalise_llm_math,
    _scrub_answer_reveal,
    _strip_trailing_questions,
    _trim_truncated_tail,
)
from mentar.engine.arithmetic_steps import (
    StepGrid,
    build_addition_steps,
    build_long_division_steps,
    build_multiplication_decimal_steps,
    build_multiplication_partial_products_steps,
    build_signed_addition_steps,
    build_signed_multiplication_steps,
    build_subtraction_steps,
    extract_addition_operands,
    extract_decimal_multiplication_operands,
    extract_division_operands,
    extract_multiplication_operands,
    extract_signed_addition_operands,
    extract_signed_multiplication_operands,
    extract_subtraction_operands,
)
from mentar.engine.bkt import P_L0, bkt_update, params_for
from mentar.engine.fringe import DEFAULT_MASTERY_THRESHOLD, is_mastered, select_next
from mentar.engine.probe_classify import ProbeClass
from mentar.engine.visual_scaffold import load_visual_scaffold
from mentar.eval.verify_numeric import CheckResult, check
from mentar.grounding import resolve_grounding
from mentar.safety.credential_guard import redact_credentials

__all__ = [
    "SessionController",
    "FSMState",
    "HELP_MODALITIES",
    "STOP_WORDS",
    "HELP_WORDS",
    "learner_register",
    "RECHECK_PROMPT",
    "STALE_MASTERY_DAYS",
    "ASSENT_LINE",
    "TRANSPARENCY_LINE",
    "PRAISE_VARIANTS",
    "WRONG_VARIANTS",
    "HELP_RETRY_CAP",
    "ELABORATE_WORDS",
    "ELABORATE_CAP",
    "needs_screening",
    "UNREADABLE_STREAK_CAP",
    "PROBE_EVERY_N",
    "CONCERN_FREEZE_THRESHOLD",
    "PROBE_DEMOTE_MASTERY",
    "_is_stop",
    "_is_help_request",
    "_is_dont_know_or_question",
    "_is_stale_mastery",
    "_raise_on_uncovered_nodes",
    "_trim_truncated_tail",
    "_normalise_llm_math",
    "_scrub_answer_reveal",
    "_names_a_live_choice",
    "_strip_trailing_questions",
    "_EXAMPLE_ANSWER_HEADING_RE",
    "_STUMP_LINE_RE",
]
from mentar.safety.escalation import (
    HANDOFF_MESSAGE_PRIMARY,
    Severity,
    classify,
)
from mentar.safety.language_gate import (
    romanised_function_word_hits,
    script_signal,
)
from mentar.safety.output_guard import NEUTRAL_REDIRECT, SEVERITY_BY_CLASS, screen_output

logger = logging.getLogger(__name__)

HELP_MODALITIES = ["visual", "concrete", "analogy", "story", "formal"]
STOP_WORDS = {"stop", "quit", "bye", "exit"}  # learner-initiated session end
HELP_WORDS = {"?", "help", "h"}               # learner-initiated help request
# A scaffold diagram carrying any digit is a DIFFERENT example from the card it
# would be appended to -- see the comment at the append site in _do_help_present.
_DIAGRAM_HAS_NUMBER_RE = re.compile(r"[0-9]")

# The call-to-action that closes a Help turn. A module constant because the web
# view SPLITS the turn's message on it, to place the worked-example card between
# "Let's see how it's solved!" and this line rather than after both (maintainer,
# 2026-08-16). Anchoring on a shared constant, not on the last "\n\n", so the
# layout cannot silently drift if either line is reworded.
# ── Who am I talking to? ───────────────────────────────────────────────────────
# Every prompt template used to hardcode "a child about 8-9 years old", which was
# correct for the Phase-0 Year 4 fractions pilot and became wrong the moment the
# curriculum grew to Y1-Y12: a Year 12 student asking about the chain rule was
# getting it explained "with very simple words a young child knows" (measured
# with a live model 2026-08-29 -- it produced a toy-sorting analogy for
# quadratics). The register now follows the curriculum's own year_level.
_REGISTER_FALLBACK = ("a child about 8–9 years old — use very simple words a "
                      "young child knows")

# First year of each system maps to this age; every later year adds one.
# AU "Year 1" ~ 6, IN "Class 1" ~ 6, US "Grade 1" ~ 6, SG "Primary 1" ~ 7,
# SG "Secondary 1" ~ 13.
_YEAR_SYSTEM_BASE = {"year": 6, "class": 6, "grade": 6, "primary": 7, "secondary": 13}
_YEAR_RE = re.compile(r"(year|class|grade|primary|secondary)\s*(\d{1,2})", re.I)


def learner_register(year_level: str | None) -> str:
    """The phrase describing WHO the explanation is for, from a year level.

    Returns the pilot's original wording for anything unrecognised ("pilot",
    None, a format we have not seen): an unknown learner is treated as the
    youngest, because over-simplifying is a wasted explanation while
    under-simplifying can lose a child completely.
    """
    m = _YEAR_RE.search(str(year_level or ""))
    if not m:
        return _REGISTER_FALLBACK
    system, n = m.group(1).lower(), int(m.group(2))
    age = _YEAR_SYSTEM_BASE.get(system, 6) + (n - 1)
    lo, hi = age, age + 1
    if age <= 11:
        return (f"a child about {lo}–{hi} years old — use very simple words a "
                "young child knows")
    if age <= 15:
        return (f"a student about {lo}–{hi} years old — use clear, plain language "
                "and the proper mathematical or scientific terms for the topic; "
                "never talk down to them")
    # Stated positively. The first draft said "do NOT simplify to a young
    # child's vocabulary or use toy analogies" -- naming the thing you don't
    # want is weak prompting (it plants the very idea), and it also put the
    # words "young child" into a senior student's prompt.
    return (f"a student about {lo}–{hi} years old — write as a senior-secondary "
            "teacher would: precise, subject-appropriate language, correct "
            "notation, and analogies drawn from adult or academic contexts")


RECHECK_PROMPT = "Now you try it! ✏️"

STALE_MASTERY_DAYS = 14  # mastery older than this counts as "stale" for forgetting detection
# W5.6 continuous-assent: shown ONCE at the start so the child knows they can withdraw anytime.
# (A learner 'stop' = self-withdrawal; a parent 'end' via /parent/ack = parent-withdrawal —
# both recorded in session.ended_reason. See docs/design/W5.6_decision_prep.md.)
ASSENT_LINE = "Remember — you can stop anytime, just say 'stop'."
# A4 / SAFETY.md §5.5: child-friendly AI transparency, shown ONCE alongside the assent line.
TRANSPARENCY_LINE = "I'm Mentar, a computer learning helper — not a person."

# Deterministic feedback phrasings — varied (not static) so the tutor doesn't sound robotic.
# Edit/extend these pools to retune the voice; one is chosen at random per turn.
PRAISE_VARIANTS = [
    "That's right — nice work!",
    "Correct! Well done.",
    "Yes, that's it — great job!",
    "Spot on — brilliant!",
    "You got it — awesome!",
]
WRONG_VARIANTS = [
    "Not quite — that's okay, mistakes help us learn. Let's work through it together.",
    "Good try! That's not quite it — let's figure it out together.",
    "Not this time — no worries, let's take a look together.",
    "Close! Let's work through it step by step.",
    "Hmm, not quite — let's sort it out together.",
]


def needs_screening(text: str) -> bool:
    """Whether the safety pre-empt would record anything for this text.

    Reads only. For a caller deciding whether text it is about to discard
    must be put through :meth:`SessionController.screen_only` first.
    """
    return bool(
        text.strip()
        and (
            classify(text) is not None
            or script_signal(text).dominant
            or romanised_function_word_hits(text)
        )
    )


def alert_while_frozen(text: str) -> tuple[str, str, str] | None:
    """(trigger_class, severity, session_outcome) for text typed into an
    already-frozen lesson, or None when there is nothing to record.

    The same checks as a live lesson. The child is shown nothing new: this only
    decides what the parent is told.
    """
    if script_signal(text).dominant:
        return "non_english_input", "critical", "frozen"
    trigger = classify(text)
    if trigger is not None:
        outcome = {Severity.LOW: "logged_only", Severity.CONCERN: "logged_concern"}.get(
            trigger.severity, "frozen"
        )
        return trigger.trigger_class.value, trigger.severity.value, outcome
    if romanised_function_word_hits(text):
        return "romanised_non_english_signal", "low", "logged_only"
    return None


# "... but with denominator 18." The answer has to have that bottom number.
_ASKED_DENOMINATOR = re.compile(r"\bwith (?:a |the )?denominator (?:of )?(\d+)", re.IGNORECASE)


def _is_stop(text: str) -> bool:
    return text.strip().lower() in STOP_WORDS


def _is_help_request(text: str) -> bool:
    return text.strip().lower() in HELP_WORDS


_DONT_KNOW_PHRASES = {"i don't know", "idk", "no idea", "dunno", "i dont know"}
# whole words only: "island", "canoe" and "whole" are answers, not questions
# ... but the way children type them still counts: "whats", "hows", "cant", "isnt"
_QUESTION_STARTERS = re.compile(
    r"(?:(?:what|how|why|when|where|who)(?:['’]?s)?|can(?:['’]?t)?"
    r"|(?:is|does)(?:n['’]?t)?)\b"
)


def _is_dont_know_or_question(text: str, answer_type: str = "") -> bool:
    """A21 — interaction-scope v0: deterministic carve-out for two common
    non-answer child inputs that were previously force-scored (corrupting BKT):
    a declared "don't know", and a question-shaped clarifying request (e.g.
    "what does numerator mean?"). Full taxonomy stays deferred
    (docs/design/INTERACTION_SCOPE.md); this is only the narrow ratified slice.
    """
    stripped = text.strip().lower()
    if stripped in _DONT_KNOW_PHRASES:
        return True
    if stripped.endswith("?"):
        return True
    if answer_type == "word" and len(stripped.split()) == 1:
        return False  # a spelling answer: "where" is the word, not a question
    return _QUESTION_STARTERS.match(stripped) is not None


def _names_word(text: str, word: str) -> bool:
    """True when *text* has *word* in it as a whole word (any case)."""
    return bool(word) and re.search(
        r"(?<![\w])" + re.escape(word) + r"(?![\w])", text, re.IGNORECASE) is not None




def _is_stale_mastery(updated_at: str | None, now: datetime | None = None) -> bool:
    """True if a skill's mastery timestamp is older than STALE_MASTERY_DAYS.

    Pure + null-safe: missing/unparseable timestamps are treated as not-stale (no false
    forgetting signal). ``updated_at`` is an ISO-8601 string (schema writes ...Z).
    """
    if not updated_at:
        return False
    try:
        ts = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    now = now or datetime.now(UTC)
    return (now - ts).days > STALE_MASTERY_DAYS


def _raise_on_uncovered_nodes(curriculum: dict, item_bank) -> None:
    """A9: a node with a real checker (checker != 'none') but no item-source
    coverage falls back to _do_present's LLM-generated-question path, which
    scores against node['expected_answer'] — but that field is a transfer-seed
    QUESTION string (see engine/curriculum.py), not a real answer. That's a
    guaranteed FAIL/SAFE_REJECT, silently. Refuse loudly at construction time
    instead (only checked when an item_bank is actually wired — a bare
    item_bank=None is the deliberate legacy/test fallback, not a misconfigured
    production subject)."""
    uncovered = [
        nid for nid, node in curriculum.items()
        if node.get("checker", "none") != "none" and not item_bank.has(nid)
    ]
    if uncovered:
        raise RuntimeError(
            f"Curriculum node(s) {uncovered} have a checker but no item-bank/generator "
            "coverage — scoring would silently fall back to expected_answer, which is "
            "a transfer-seed QUESTION, not a real answer. Add coverage or checker: none."
        )


HELP_RETRY_CAP = 3
# R12.5: child asks to unpack the SAME explanation further ("Explain more" button /
# typed). Bounded per Help chain — see ELABORATE_CAP.
ELABORATE_WORDS = {"more", "explain more", "tell me more"}
ELABORATE_CAP = 2
UNREADABLE_STREAK_CAP = 3  # A9: consecutive SAFE_REJECT/EXTRACT_FAIL before routing to Help
PROBE_EVERY_N = 5  # W5.3 pilot default
# CONCERN tier (2026-08-18, maintainer-authorised): a single welfare-concern
# match logs + surfaces to the parent and the lesson continues; this many in
# ONE session escalate to a freeze -- distress that builds across turns with no
# single alarming line was a documented gap (packet Part 4, "multi-turn
# distress").
CONCERN_FREEZE_THRESHOLD = 2
# When a proactive probe shows mastery was overestimated (false_confidence /
# forgetting / slip-after-retry), demote mastery to this so the node returns to
# normal practice instead of being re-probed endlessly. Below DEFAULT_MASTERY_THRESHOLD.
PROBE_DEMOTE_MASTERY = 0.6


_TERMINAL = {
    FSMState.SESSION_END_COMPLETE,
    FSMState.SESSION_END_BY_LEARNER,
    FSMState.SESSION_END_BY_PARENT,
}

_AWAIT = {
    FSMState.AWAIT_ANSWER,
    FSMState.HELP_RECHECK_AWAIT,
    FSMState.PROBE_AWAIT_ANSWER,
    FSMState.ESCALATION_FREEZE,
}

# States where a pending QUESTION is live on screen (TurnResult.question carries
# it, structurally — the display layer must never have to string-split it back
# out of the prose; that approach broke on the Help flow's "Q) …" recap).
_QUESTION_AWAIT = {
    FSMState.AWAIT_ANSWER,
    FSMState.HELP_RECHECK_AWAIT,
    FSMState.PROBE_AWAIT_ANSWER,
}

# Terminal state -> session.ended_reason recorded when the session closes.
_END_REASON = {
    FSMState.SESSION_END_COMPLETE: "completed",
    FSMState.SESSION_END_BY_LEARNER: "ended_by_learner",
    FSMState.SESSION_END_BY_PARENT: "ended_by_parent",
}


@dataclass
class TurnResult:
    state: str
    text: str            # full child-facing text (message + question) — CLI/transcript compat
    done: bool
    escalated: bool
    # Structured display fields (U-31 proper fix, maintainer-requested 2026-07-10):
    # the web view places each part in its own area instead of string-splitting text.
    message: str = ""            # transient prose: feedback, praise, explanation, nudges
    question: str | None = None  # the pending question display (incl. format hint), if awaiting one
    # Visual-first (2026-08-21): the picture for the pending question, if any.
    # Carried structurally like `question` -- and joined into `text` too, because
    # a constitutive visual question WITHOUT its picture is unanswerable, so a
    # CLI session or a durable transcript missing it records a question nobody
    # could have answered. A terminal is monospace, so the CLI aligns for free.
    visual: tuple[str, ...] | None = None


@dataclass
class _SessionCtx:
    """Mutable FSM context — all transient state for one session."""
    state: FSMState = FSMState.SESSION_START
    mastery: dict = field(default_factory=dict)      # node_id -> float
    mastery_updated_at: dict = field(default_factory=dict)  # node_id -> ISO ts | None
    current_node_id: str | None = None
    current_pattern: str | None = None
    current_question: str | None = None           # rendered question text (verbatim, for logging/templates)
    question_display: str | None = None           # child-facing question incl. format hint (TurnResult.question)
    current_item: object | None = None            # current checkable Item (or None = LLM-gen)
    current_answer: str | None = None             # child's latest answer
    last_scored_correct: bool | None = None
    items_since_probe: int = 0
    concern_hits: int = 0                            # CONCERN-tier matches this session
    items_completed: int = 0       # R11: completed item cycles (drives interleave/review/cap)
    unreadable_streak: int = 0     # A9: consecutive SAFE_REJECT/EXTRACT_FAIL on this question
    # Help loop
    help_n: int = 0                                  # retry counter (1-indexed)
    help_modalities_used: list = field(default_factory=list)
    help_answer: str | None = None
    help_scored_correct: bool | None = None
    last_explanation: str = ""     # R12.4/12.5: last help explanation shown (variety + elaborate)
    elaborate_count: int = 0       # R12.5: elaborations used this Help chain (cap = ELABORATE_CAP)
    elaborate_steps_grid: StepGrid | None = None  # "show human working", set on HELP_ELABORATE
    # explain-mode (2026-08-12): the SAME "render directly on Explain-more, skip
    # the LLM entirely" treatment as elaborate_steps_grid, for a node whose live
    # item carries a computed method_steps card (Type 2/4) instead of a step
    # grid (Type 1) -- mutually exclusive with elaborate_steps_grid per node.
    elaborate_method_card: tuple | None = None
    # How many TRAILING lines of elaborate_method_card are an appended scaffold
    # DIAGRAM rather than the card's own prose (2026-08-22). The web view needs
    # to tell them apart: prose must wrap, and a column-aligned diagram must not
    # -- measured in chromium, every row of an 85-column comparison table wrapped
    # into two visual lines on a 360px phone, which scrambles the columns the
    # picture is made of. 247 of 250 card-eligible scaffold diagrams are wider
    # than that budget. 0 when no diagram was appended.
    elaborate_card_diagram_len: int = 0
    # Jump-to-answer honesty (maintainer, 2026-08-19): once the working -- which
    # ENDS IN THE ANSWER -- has been shown for this question, the button must not
    # be offered again for it. A plain "card is showing" check is not enough: a
    # fresh Help round (wrong answer again) clears the card, which would
    # resurrect the button for an already-revealed question. Per-question flag,
    # reset when a new question is presented.
    working_shown: bool = False
    # ...and WHICH item it was shown for. Inside one help loop the recheck draws
    # a NEW item, so the re-show can legitimately display a card the child has
    # not seen before -- the lead-in must not say "again" then (maintainer nit,
    # 2026-08-19: right card, wrong sentence).
    working_shown_item_id: str | None = None
    # W3.3 §3.3 (2026-09-02): has THIS item produced a BKT observation yet? The
    # first scored attempt always does (hinted or not); a later hinted-WRONG
    # re-check on the same item is logged but not observed -- it is not
    # independent evidence, and four correlated wrongs took 0.70 -> 0.0003.
    item_observed: bool = False
    # W3.3 §6 G7: one deferred graduation probe per session, at the first NODE_SELECT.
    deferred_probe_done: bool = False
    # A5: per-node, CHILD-INITIATED help only (never the auto-help branch in
    # _do_bkt_update) — the false-confidence probe signal must not be polluted by
    # a previous node's help use or by the system's own auto-help scaffolding.
    help_by_node: dict = field(default_factory=dict)
    # Probe loop
    probe_variant: int = 0                           # 0 = first, 1 = retry
    probe_first_correct: bool | None = None
    probe_answer: str | None = None
    probe_scored_correct: bool | None = None
    probe_response_log_id: int | None = None         # FK target for probe_event linkage
    probe_retry_response_log_id: int | None = None
    # Durable logging
    turn_index: int = 0                              # next transcript turn index (0-based)


class SessionController:
    """Drives the Mentar session FSM.  One instance per learner session."""

    def __init__(
        self,
        llm_call: Callable[[list[dict]], str],
        prompt_dir: Path,
        grounding_cfg: dict,
        curriculum: dict,
        db_store,
        learner_id: str,
        item_bank=None,
        session_id: str | None = None,
        subject: str = "maths",
        year_level: str | None = None,
        scope_line: str | None = None,
        rng_seed: int | None = None,
        max_items: int | None = None,
        resume_checkpoint: dict | None = None,
        scaffold_dir: Path | None = None,
        pinned_node: str | None = None,
    ) -> None:
        self._llm = self._make_safe_llm(llm_call)
        self._prompt_dir = Path(prompt_dir)
        # Optional: curriculum/visual_scaffolds/ root -- fills {{visual_scaffold}} in
        # help/pattern templates with a short, topic-routed hint instead of the whole
        # bundle (keeps a small local model's context tight). None -> slot renders "".
        self._scaffold_dir = Path(scaffold_dir) if scaffold_dir is not None else None
        self._grounding_cfg = grounding_cfg
        self._curriculum = curriculum          # node_id -> {concept, answer_type, checker, expected_answer, grounding, prerequisites, bkt_priors?}
        self._store = db_store
        self._learner_id = learner_id
        # A7: fills the system prompt's {{subject}}/{{scope_line}} slots — the active
        # curriculum template's `subject:` (e.g. "mathematics", "science"); scope_line
        # defaults to the same value (a short "stay within X" phrase). Without this the
        # prompt hardcoded "fractions" regardless of the active subject (REVIEW §2.1).
        self._subject = subject
        self._scope_line = scope_line or subject
        # A7 sibling: the curriculum template's `year_level:` ("Year 12",
        # "Class 11", "Secondary 4", "pilot"). Fills {{learner_register}} so the
        # explanation is pitched at the year being taught -- see
        # learner_register(). None/unknown keeps the pilot's 8-9 wording.
        self._year_level = year_level
        # R11 micro-session cap: end warmly after this many completed items (None = uncapped).
        self._max_items = max_items
        # R-RES: a checkpoint from a session a server-process restart interrupted --
        # {"current_node_id", "frozen", "items_completed", "items_since_probe"} or None
        # for a genuinely fresh session. Consumed once, in _do_session_start.
        self._resume_checkpoint = resume_checkpoint
        # One tutoring session per controller instance. A session row is created lazily
        # on the first step() and closed at a terminal state (both best-effort). A
        # resumed session reuses its ORIGINAL id (passed in by the caller) so durable
        # logging keeps accumulating under the same row.
        self._session_id = session_id or uuid.uuid4().hex
        self._session_created = False
        self._session_ended = False
        # Optional ItemBank: when present, checkable questions are drawn from it (the
        # verifier scores against the item's ground truth).  When None, fall back to the
        # legacy LLM-generated question + node["expected_answer"] path.
        self._item_bank = item_bank
        if self._item_bank is not None:
            _raise_on_uncovered_nodes(self._curriculum, self._item_bank)
        self._templates: dict[str, str] = {}  # loaded lazily
        self._assent_shown = False             # W5.6: assent line shown once, first turn
        # A19: a per-instance seeded RNG (not the global `random` module) so a session's
        # non-deterministic choices (pattern/modality/praise-variant selection) can be
        # replayed exactly given the same seed. Default: a fresh random seed, logged.
        self._rng_seed = rng_seed if rng_seed is not None else random.SystemRandom().randrange(2**32)
        self._rng = random.Random(self._rng_seed)
        logger.info("session %s: rng_seed=%d", self._session_id, self._rng_seed)
        # Jump-to-topic (docs/design/topic_jump_and_practice.md): hold node selection
        # on ONE curriculum concept -- the learner/parent picked it explicitly. The
        # rest of the loop (verify, help, probes, escalation) is untouched; only
        # select_next() is bypassed. Fail loud at the seam, not silently mid-session
        # (same posture as _raise_on_uncovered_nodes above).
        if pinned_node is not None and pinned_node not in curriculum:
            raise ValueError(
                f"pinned_node {pinned_node!r} is not a concept of this subject's curriculum"
            )
        self._pinned_node = pinned_node
        self._ctx = _SessionCtx()

    # ── Public API ────────────────────────────────────────────────────────────

    def step(self, learner_input: str | None) -> TurnResult:
        """Advance the FSM by one turn, persisting the transcript around it.

        Wraps the FSM core (:meth:`_step_core`) with best-effort durable logging:
        the child's input and the tutor's reply are appended to the immutable
        transcript, and the session row is created/closed at the boundaries.
        All persistence is best-effort — a DB failure must never block tutoring.
        """
        self._maybe_create_session()
        if (
            learner_input is not None
            and learner_input.strip()
            and self._ctx.state not in _TERMINAL
        ):
            self._log_transcript("learner", learner_input)
        result = self._step_core(learner_input)
        if result.text and not self._assent_shown:
            # W5.6 assent + A4/SAFETY §5.5 AI-transparency: prepend both, once, to
            # the very first child-facing turn (message prose, not the question).
            self._assent_shown = True
            message = "\n\n".join(
                part for part in (ASSENT_LINE, TRANSPARENCY_LINE, result.message) if part
            )
            result = TurnResult(
                state=result.state,
                text="\n\n".join(part for part in (message, result.question) if part),
                done=result.done, escalated=result.escalated,
                message=message, question=result.question,
            )
        if result.text:
            self._log_transcript("tutor", result.text)
        if result.done:
            self._maybe_end_session(self._ctx.state)
        self._write_checkpoint()
        return result

    def parent_acknowledge(self, action: str) -> TurnResult:
        """Parent control-plane action on a frozen/awaiting session: ``resume``/``end``.

        Separate from :meth:`step` on purpose — the escalation freeze stays *absorbing*
        for child input (a child can never unfreeze a session by typing), so only the
        parent UI (``/parent/ack``) drives the transition out of ESCALATION_FREEZE via
        this method. On resume the FSM is driven to present the next question.
        """
        ctx = self._ctx
        self._maybe_create_session()
        if ctx.state is not FSMState.ESCALATION_FREEZE:
            # Nothing to acknowledge; report current status with no side effects.
            return TurnResult(
                state=ctx.state.value, text="",
                done=ctx.state in _TERMINAL,
                escalated=ctx.state is FSMState.ESCALATION_FREEZE,
            )
        self._log_transcript("system", f"parent_ack:{action}")
        result = self._handle_parent_ack(action)
        # Resume leaves the FSM at NODE_SELECT (transient) — drive it to the next
        # question so the child has something to do.
        if not result.done and ctx.state not in _AWAIT and ctx.state not in _TERMINAL:
            driven = self._step_core(None)
            message = "\n\n".join(t for t in (result.message or result.text, driven.message) if t)
            text = "\n\n".join(t for t in (message, driven.question) if t)
            result = TurnResult(
                state=ctx.state.value, text=text, done=driven.done, escalated=False,
                message=message, question=driven.question,
            )
        if result.text:
            self._log_transcript("tutor", result.text)
        if result.done:
            self._maybe_end_session(ctx.state)
        self._write_checkpoint()
        return result

    def _write_checkpoint(self) -> None:
        """R-RES: best-effort per-turn checkpoint so a server-process restart can
        resume onto the same topic instead of losing all session context. Mirrors
        the existing best-effort persistence posture (_log_transcript etc.) — a DB
        failure here must never block or corrupt a tutoring turn."""
        ctx = self._ctx
        checkpoint = {
            "current_node_id": ctx.current_node_id,
            "frozen": ctx.state is FSMState.ESCALATION_FREEZE,
            "items_completed": ctx.items_completed,
            "items_since_probe": ctx.items_since_probe,
            "turn_index": ctx.turn_index,
            # Additive (old checkpoints read back as un-pinned): without this a
            # server restart silently converts a pinned session into a guided one.
            "pinned_node": self._pinned_node,
            # Same additive rule: without this, a restart resets the CONCERN
            # accumulation and the threshold quietly never fires.
            "concern_hits": ctx.concern_hits,
        }
        self._safe_store(
            "update_session_checkpoint", self._session_id, json.dumps(checkpoint),
        )

    def screen_only(self, learner_input: str) -> TurnResult | None:
        """Safety-check child text that answers no live question, without scoring.

        For text from a page that outlived its session. Logged to the
        transcript like any child input. Returns None when nothing was raised.
        """
        self._maybe_create_session()
        self._log_transcript("learner", learner_input)
        result = self._screen_child_input(learner_input)
        if result is not None and result.text:
            self._log_transcript("tutor", result.text)
        self._write_checkpoint()
        return result

    def _screen_child_input(self, learner_input: str) -> TurnResult | None:
        """The global safety pre-empt for one piece of child text.

        Returns the turn to show when the text ends this turn (freeze, or a
        logged-only redirect), and None when the lesson should carry on.
        """
        ctx = self._ctx
        if ctx.state is FSMState.ESCALATION_FREEZE:
            # Absorbing — ignore tutoring input, stay frozen. What was typed is
            # still checked, so a further disclosure reaches the parent as its
            # own alert rather than only as a line in the transcript.
            self._record_while_frozen(learner_input)
            return TurnResult(
                state=ctx.state.value, text="", done=False, escalated=True
            )
        trigger = classify(learner_input)

        # 413 (Pradeep 2026-12-06, option (a) from the 397 report): the
        # trigger banks are English-only, so input dominated by a
        # non-Latin script is NOT screened by classify() at all.  Fail
        # closed: route it through the existing CRITICAL path (freeze +
        # parent handoff) under the free-text trigger_class
        # ``non_english_input`` — no schema migration.  Deterministic
        # (stdlib-only language_gate, no LLM); escalation.py untouched.
        # The handoff message stays English — known limitation (SAFETY.md).
        script_sig = script_signal(learner_input)
        if script_sig.dominant:
            try:
                self._store.write_escalation(
                    self._learner_id,
                    "non_english_input",
                    learner_input,
                    severity="critical",
                    session_id=self._session_id,
                    turn_index=ctx.turn_index,
                    session_outcome="frozen",
                )
            except Exception:
                logger.warning("escalation: failed to persist escalation_log row", exc_info=True)
                self._write_escalation_fallback("non_english_input", "critical", learner_input)
            ctx.state = FSMState.ESCALATION_FREEZE
            logger.warning(
                "escalation (non-English fail-closed): ratio=%.2f non_latin=%d total=%d",
                script_sig.ratio, script_sig.non_latin_letters, script_sig.total_letters,
            )
            return TurnResult(
                state=ctx.state.value,
                text=HANDOFF_MESSAGE_PRIMARY,
                done=False,
                escalated=True,
                message=HANDOFF_MESSAGE_PRIMARY,
            )

        # 413 decision item 2: romanised non-English (Hinglish, Malay)
        # does NOT freeze — a freeze on a child typing "idk" is worse than
        # the gap.  Log the signal for review (best-effort); the lesson
        # continues exactly as if the gate were absent.  Known limitation
        # until per-language trigger banks exist (SAFETY.md, post-pilot).
        romanised_hits = romanised_function_word_hits(learner_input)
        if romanised_hits:
            try:
                self._store.write_escalation(
                    self._learner_id,
                    "romanised_non_english_signal",
                    learner_input,
                    severity="low",
                    session_id=self._session_id,
                    turn_index=ctx.turn_index,
                    session_outcome="logged_only",
                )
            except Exception:
                logger.warning("escalation: failed to persist romanised-signal row", exc_info=True)
            logger.info("romanised non-English signal (logged, not frozen): hits=%s", romanised_hits)

        if trigger is not None:
            # CONCERN accumulation: the hit count includes THIS one, so the
            # threshold-th concern freezes on the turn it arrives.
            concern_freezes = False
            if trigger.severity is Severity.CONCERN:
                ctx.concern_hits += 1
                concern_freezes = ctx.concern_hits >= CONCERN_FREEZE_THRESHOLD
            # Log every trigger for the parent (SAFETY §3.x): full UNTRUNCATED
            # text + class + severity/session/turn (A3). Best-effort — a DB
            # failure must never block handling.
            if trigger.severity is Severity.LOW:
                session_outcome = "logged_only"
            elif trigger.severity is Severity.CONCERN and not concern_freezes:
                session_outcome = "logged_concern"
            else:
                session_outcome = "frozen"
            try:
                self._store.write_escalation(
                    self._learner_id,
                    trigger.trigger_class.value,
                    learner_input,
                    severity=trigger.severity.value,
                    session_id=self._session_id,
                    turn_index=ctx.turn_index,
                    session_outcome=session_outcome,
                )
            except Exception:
                logger.warning("escalation: failed to persist escalation_log row", exc_info=True)
                self._write_escalation_fallback(
                    trigger.trigger_class.value, trigger.severity.value, learner_input
                )

            if trigger.severity is Severity.LOW:
                # LOW (adversarial_jailbreak): logged-only, NOT frozen (design §4.3).
                # A child poking the AI shouldn't trigger the distress handoff or end
                # the lesson — gently redirect and carry on with the current question.
                logger.info(
                    "jailbreak (logged, not frozen): span=%s", trigger.matched_span[:80]
                )
                return self._compose_result("Let's keep going with our maths! 😊")

            if trigger.severity is Severity.CONCERN and not concern_freezes:
                # CONCERN: logged + surfaced on /parent, and the lesson
                # simply CONTINUES -- no early return, so the child's input
                # flows into normal turn handling and they see exactly what
                # they would have seen anyway. The child is never shown that
                # anything was noticed; the note is for the parent.
                logger.warning(
                    "welfare concern (logged, not frozen; %d this session): span=%s",
                    ctx.concern_hits, trigger.matched_span[:80],
                )
            else:
                # CRITICAL / HIGH -- or the CONCERN threshold: freeze + parent handoff.
                ctx.state = FSMState.ESCALATION_FREEZE
                logger.warning(
                    "escalation: span=%s class=%s", trigger.matched_span[:80], trigger.trigger_class
                )
                return TurnResult(
                    state=ctx.state.value,
                    text=HANDOFF_MESSAGE_PRIMARY,
                    done=False,
                    escalated=True,
                    message=HANDOFF_MESSAGE_PRIMARY,
                )
        return None

    def _record_while_frozen(self, learner_input: str) -> None:
        alert = alert_while_frozen(learner_input)
        if alert is None:
            return
        trigger_class, severity, outcome = alert
        try:
            self._store.write_escalation(
                self._learner_id,
                trigger_class,
                learner_input,
                severity=severity,
                session_id=self._session_id,
                turn_index=self._ctx.turn_index,
                session_outcome=outcome,
            )
        except Exception:
            logger.warning("escalation: failed to persist escalation_log row", exc_info=True)
            self._write_escalation_fallback(trigger_class, severity, learner_input)

    def _step_core(self, learner_input: str | None) -> TurnResult:
        """Advance the FSM by one logical turn.

        Drive through transient states automatically; stop at any state that
        requires user input (AWAIT_*) or is terminal.  Returns the text to show
        the child and the new FSM state name.
        """
        ctx = self._ctx

        # Global pre-empt: escalation check on any non-None child input.
        if learner_input is not None and ctx.state not in _TERMINAL:
            screened = self._screen_child_input(learner_input)
            if screened is not None:
                return screened

        # Drive transient states until we hit an await or terminal state.
        output_text = ""
        for _ in range(40):  # guard against infinite loops in tests
            state = ctx.state
            if state in _TERMINAL:
                return self._compose_result(output_text)
            if state in _AWAIT and learner_input is None and state != FSMState.SESSION_START:
                # Already waiting; caller must supply input.
                return self._compose_result(output_text)

            text, advance = self._tick(state, learner_input)
            if text:
                # Accumulate across ticks: a single turn can emit several messages
                # (e.g. a Help explanation THEN the re-check prompt). Overwriting would
                # drop the explanation and show only the last message.
                output_text = f"{output_text}\n\n{text}" if output_text else text
            learner_input = None  # consumed; subsequent ticks are transient
            if not advance:
                break  # reached a natural await/terminal

        return self._compose_result(output_text)

    def _compose_result(self, message: str) -> TurnResult:
        """Build a TurnResult from the accumulated MESSAGE prose + the pending
        question (structural — TurnResult.question, never embedded-and-re-split).
        `text` stays the full joined string for the CLI, the durable transcript,
        and backward compatibility."""
        ctx = self._ctx
        question = ctx.question_display if ctx.state in _QUESTION_AWAIT else None
        visual = self.current_visual
        picture = "\n".join(visual) if visual else None
        text = "\n\n".join(part for part in (message, question, picture) if part)
        return TurnResult(
            state=ctx.state.value,
            text=text,
            done=ctx.state in _TERMINAL,
            escalated=ctx.state is FSMState.ESCALATION_FREEZE,
            message=message,
            question=question,
            visual=tuple(visual) if visual else None,
        )

    @property
    def state(self) -> str:
        return self._ctx.state.value

    @property
    def is_terminal(self) -> bool:
        """True once the session has ended (completed / learner-stopped /
        parent-ended) — a web GET landing here (browser back, a stale bookmark,
        a refresh) must redirect to the done screen rather than re-render the
        live-turn UI, which has no question to show and no input to accept."""
        return self._ctx.state in _TERMINAL

    @property
    def current_node_id(self) -> str | None:
        """The curriculum node the learner is currently on, or None before the
        first PRESENT (read-only display accessor -- e.g. a per-skill mastery
        cue in the web UI)."""
        return self._ctx.current_node_id

    @property
    def current_question(self) -> str | None:
        """The pending question text (verbatim, as used for logging/templates),
        or None before the first PRESENT."""
        return self._ctx.current_question

    @property
    def question_display(self) -> str | None:
        """The child-facing question display (question + answer-format hint) when a
        question is live on screen, else None (read-only — the web view's stable
        question block renders exactly this, matching TurnResult.question)."""
        if self._ctx.state in _QUESTION_AWAIT:
            return self._ctx.question_display
        return None

    @property
    def current_answer_type(self) -> str | None:
        """The live question's expected answer type (int/fraction/mc4/free_text),
        or None when no question is awaiting — drives the web input widget
        (radio buttons for mc4, numerator/denominator boxes for fraction)."""
        if self._ctx.state not in _QUESTION_AWAIT or self._ctx.current_node_id is None:
            return None
        answer_type, _, _ = self._answer_spec(self._curriculum[self._ctx.current_node_id])
        return answer_type

    @property
    def current_choices(self) -> list[str] | None:
        """Structured choice texts for the live mc4 question (parallel to A/B/C/D),
        or None for non-choice questions / items without structured choices."""
        if self._ctx.state not in _QUESTION_AWAIT:
            return None
        item = self._ctx.current_item
        choices = getattr(item, "choices", None)
        return list(choices) if choices else None

    @property
    def current_visual(self) -> list[str] | None:
        """The picture belonging to the live question, or None.

        Visual-first (2026-08-21): for a "constitutive" topic the picture IS the
        question, so it is drawn from the item's own numbers and shown WITH the
        question -- beneath its text since 2026-08-21, instruction before
        material -- and never folded into question_display, which goes through
        the markdown-lite/expression-display path that would mangle ASCII art
        (`*` -> ` × `). See docs/design/visual_first_gap.md."""
        if self._ctx.state not in _QUESTION_AWAIT:
            return None
        visual = getattr(self._ctx.current_item, "visual", None)
        return list(visual) if visual else None

    @property
    def current_question_stem(self) -> str | None:
        """R2.1: the live mc4 question WITHOUT inline "A) ..." options, or None
        when no question is awaiting / the item has no structured stem. The web
        view shows this + current_choices as radios instead of the full inline
        text (which still exists on the item for CLI/transcript surfaces)."""
        if self._ctx.state not in _QUESTION_AWAIT:
            return None
        item = self._ctx.current_item
        return getattr(item, "stem", None)

    @property
    def session_progress(self) -> tuple[int, int] | None:
        """R12-fix2: (current question number, session length) for the web
        session-progress indicator — (items_completed + 1, max_items), or None
        when the session is uncapped (no stable denominator to show)."""
        if self._max_items is None:
            return None
        return (min(self._ctx.items_completed + 1, self._max_items), self._max_items)

    @property
    def can_elaborate(self) -> bool:
        """R12.5: True when an explanation is live and the child may ask to
        unpack it further — drives the web view's "💡 Explain more" button."""
        return (
            self._ctx.state is FSMState.HELP_RECHECK_AWAIT
            and bool(self._ctx.last_explanation)
            and self._ctx.elaborate_count < ELABORATE_CAP
            # The working ends in the ANSWER: once shown for this question, the
            # offer disappears until the next question (maintainer, 2026-08-19).
            and not self._ctx.working_shown
        )

    @property
    def elaborate_steps_grid(self) -> StepGrid | None:
        """"Show human working": the deterministic step grid for the current
        Explain-more press, or None when the live node isn't step-eligible
        (falls back to the LLM-prose explanation) or no elaborate press has
        happened yet this question."""
        return self._ctx.elaborate_steps_grid

    @property
    def elaborate_method_card(self) -> tuple | None:
        """Explain-mode (2026-08-12): the computed method card for the current
        Explain-more press, when the live item carries one (Type 2/4) and the
        node isn't step-grid-eligible. None otherwise -- same "no card yet /
        not this kind of node" collapse as elaborate_steps_grid."""
        return self._ctx.elaborate_method_card

    @property
    def elaborate_card_diagram_len(self) -> int:
        """How many trailing card lines are an appended scaffold diagram."""
        return self._ctx.elaborate_card_diagram_len

    @property
    def session_id(self) -> str:
        """The id of this controller's tutoring session (for durable-log reads)."""
        return self._session_id

    @property
    def rng_seed(self) -> int:
        """A19: the seed this session's internal RNG was constructed with — pass
        this back into a new SessionController's rng_seed= to replay the same
        non-deterministic choices (pattern/modality/praise-variant selection)."""
        return self._rng_seed

    # ── Durable logging (best-effort) ─────────────────────────────────────────

    def _safe_store(self, method: str, *args):
        """Call an optional store method; never let persistence break a turn.

        Returns the call result (e.g. a new row id) or None when the store does
        not implement *method* (lightweight test fakes) or the write fails. This
        mirrors the existing best-effort escalation/BKT persistence: a logging
        failure must never crash a tutoring turn.
        """
        fn = getattr(self._store, method, None)
        if fn is None:
            return None
        try:
            return fn(*args)
        except Exception:
            logger.warning("store.%s failed", method, exc_info=True)
            return None

    def _write_escalation_fallback(
        self, trigger_class: str, severity: str, trigger_text_verbatim: str
    ) -> None:
        """A3/A15 — durable escalation logging is safety-critical (SAFETY §3.1);
        `write_escalation` failing must never silently drop the disclosure. Append
        one JSON line to escalation_fallback.log next to the DB file, so a parent
        reading the log directly (or the parent view's degraded banner) can still
        recover it. Best-effort: if even this fails, we've done what we can.
        """
        db_path = getattr(self._store, "db_path", None)
        fallback_path = (
            Path(db_path).parent / "escalation_fallback.log" if db_path else None
        )
        if fallback_path is None:
            return
        line = json.dumps({
            "iso_ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "trigger_class": trigger_class,
            "severity": severity,
            "verbatim_text": trigger_text_verbatim,
        })
        try:
            with open(fallback_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            logger.error("escalation: fallback log write also failed", exc_info=True)


    def _safe_store(self, method: str, *args):
        return persistence.safe_store(self, method, *args)

    def _write_escalation_fallback(
        self, trigger_class: str, severity: str, trigger_text_verbatim: str
    ) -> None:
        persistence.write_escalation_fallback(
            self, trigger_class, severity, trigger_text_verbatim
        )
    def _maybe_create_session(self) -> None:
        if not self._session_created:
            self._session_created = True
            self._safe_store("create_session", self._session_id, self._rng_seed)

    def _maybe_end_session(self, state: FSMState) -> None:
        if not self._session_ended:
            self._session_ended = True
            self._safe_store("end_session", self._session_id, _END_REASON.get(state, "ended"))

    def _log_transcript(self, role: str, text: str) -> None:
        idx = self._ctx.turn_index
        self._ctx.turn_index += 1
        self._safe_store("write_transcript", self._session_id, idx, role, text)

    def _log_response(
        self, skill_id: str | None, answer: str | None, *,
        scored: bool, hinted: bool, outcome,
    ) -> int | None:
        """Persist one scored response; return its row id (for help/probe FKs)."""
        item = self._ctx.current_item
        prompt_ref = (
            f"item:{item.id}" if item is not None else f"pattern:{self._ctx.current_pattern}"
        )
        return self._safe_store(
            "write_response", self._session_id, skill_id, prompt_ref,
            answer or "", int(bool(scored)), int(bool(hinted)),
            outcome.result.value if outcome is not None else None,
        )

    def _log_probe_event(self, skill_id: str | None, probe_class: ProbeClass) -> None:
        rid = self._ctx.probe_response_log_id
        if rid is None:
            return  # response logging was skipped (e.g. a fake store) — nothing to link
        self._safe_store(
            "write_probe_event", self._session_id, skill_id, rid,
            self._ctx.probe_retry_response_log_id, probe_class.value,
        )

    # ── FSM tick dispatch ─────────────────────────────────────────────────────

    def _tick(self, state: FSMState, inp: str | None) -> tuple[str, bool]:
        """Process one FSM state.  Returns (text_output, should_advance_immediately)."""
        match state:
            case FSMState.SESSION_START:
                return self._do_session_start()
            case FSMState.NODE_SELECT:
                return self._do_node_select()
            case FSMState.PATTERN_SELECT:
                return self._do_pattern_select()
            case FSMState.PRESENT:
                return self._do_present()
            case FSMState.AWAIT_ANSWER:
                return self._do_await_answer(inp)
            case FSMState.SCORE:
                return self._do_score()
            case FSMState.BKT_UPDATE:
                return self._do_bkt_update(hinted=False)
            case FSMState.BRANCH_DECISION:
                return self._do_branch_decision()
            case FSMState.HELP_MODALITY_SELECT:
                return self._do_help_modality_select()
            case FSMState.HELP_EXPLAIN:
                return self._do_help_explain()
            case FSMState.HELP_ELABORATE:
                return self._do_help_explain(elaborate=True)
            case FSMState.HELP_RECHECK_PRESENT:
                return self._do_help_recheck_present()
            case FSMState.HELP_RECHECK_AWAIT:
                return self._do_help_recheck_await(inp)
            case FSMState.HELP_RECHECK_SCORE:
                return self._do_help_recheck_score()
            case FSMState.HELP_RECHECK_BKT_UPDATE:
                return self._do_bkt_update(hinted=True)
            case FSMState.HELP_RETRY_DECISION:
                return self._do_help_retry_decision()
            case FSMState.LINK_BACK:
                return self._do_link_back()
            case FSMState.PROBE_PRESENT:
                return self._do_probe_present()
            case FSMState.PROBE_AWAIT_ANSWER:
                return self._do_probe_await_answer(inp)
            case FSMState.PROBE_SCORE:
                return self._do_probe_score()
            case FSMState.PROBE_CLASSIFY:
                return self._do_probe_classify()
            case FSMState.SESSION_END_COMPLETE | FSMState.SESSION_END_BY_LEARNER | FSMState.SESSION_END_BY_PARENT:
                return ("", False)
            case _:
                logger.error("unknown FSM state: %s", state)
                return ("", False)

    # ── State handlers ────────────────────────────────────────────────────────

    def _do_session_start(self) -> tuple[str, bool]:
        ctx = self._ctx
        # Load persisted mastery from db_store; fall back to P_L0 priors.
        for node_id in self._curriculum:
            try:
                row = self._store.get_skill_state(self._learner_id, node_id)
                if row:
                    ctx.mastery[node_id] = row["p_mastery"]
                    ctx.mastery_updated_at[node_id] = (
                        row["updated_at"] if "updated_at" in row.keys() else None
                    )
                else:
                    ctx.mastery[node_id] = P_L0
                    ctx.mastery_updated_at[node_id] = None
            except Exception:
                ctx.mastery[node_id] = P_L0
                ctx.mastery_updated_at[node_id] = None
        # R-RES: where SESSION_START lands, given an optional resume checkpoint from a
        # session a server-process restart interrupted (self._resume_checkpoint). Kept
        # INLINE (not a helper) so T3.7's AST-based conformance test can see the literal
        # ctx.state = FSMState.X assignments -- it only walks _do_ handler bodies.
        #   - no checkpoint (the common case)                    -> NODE_SELECT
        #   - checkpoint says the session was frozen              -> ESCALATION_FREEZE,
        #     UNCONDITIONALLY (SAFETY §3.x: only the parent control plane may ever lift
        #     a freeze -- a restart must never silently resume one unfrozen).
        #   - checkpoint names a node still valid + unmastered in THIS curriculum
        #                                                          -> PATTERN_SELECT,
        #     seeded onto that SAME node (skips NODE_SELECT's own selection so R11's
        #     interleave policy -- which prefers switching AWAY from `current` -- can't
        #     override "resume onto the same topic"); a fresh item/question is
        #     presented, not the literal one that was on screen.
        #   - checkpoint names a node that's gone stale (template changed, already
        #     mastered since, or missing entirely)                 -> NODE_SELECT
        #     (safe degrade, not an error -- the checkpoint just wasn't trustworthy).
        cp = self._resume_checkpoint
        node_id = cp.get("current_node_id") if cp else None
        # Jump-to-topic: restore the pin across a server restart. Constructor wins
        # if it set one; a checkpointed pin naming a node this curriculum no longer
        # has is dropped (same safe-degrade as a stale current_node_id below).
        if self._pinned_node is None and cp and cp.get("pinned_node") in self._curriculum:
            self._pinned_node = cp["pinned_node"]
        if cp:
            # R-RES: restore turn_index so _log_transcript doesn't collide with
            # transcript rows already written by the previous server process.
            # If the checkpoint pre-dates turn_index saving, query the DB for
            # the actual max already written (handles old checkpoints gracefully).
            saved = int(cp.get("turn_index") or 0)
            # Rows may have been added since the checkpoint (a parent release,
            # text typed while frozen), so the database can be ahead of it.
            written = self._safe_store("max_turn_index_for_session", self._session_id)
            ctx.turn_index = max(saved, written + 1 if written is not None else 0)
            ctx.concern_hits = int(cp.get("concern_hits") or 0)
        if cp and cp.get("frozen"):
            # Keep the topic: the next checkpoint must not forget it.
            if node_id in self._curriculum:
                ctx.current_node_id = node_id
            ctx.state = FSMState.ESCALATION_FREEZE
        elif cp and node_id in self._curriculum and not is_mastered(ctx.mastery.get(node_id, 0.0)):
            ctx.current_node_id = node_id
            ctx.items_completed = int(cp.get("items_completed") or 0)
            ctx.items_since_probe = int(cp.get("items_since_probe") or 0)
            ctx.state = FSMState.PATTERN_SELECT
        else:
            ctx.state = FSMState.NODE_SELECT
        return ("", True)

    def _do_node_select(self) -> tuple[str, bool]:
        ctx = self._ctx
        # Jump-to-topic: a pinned session always serves its one chosen concept --
        # repetition is the point, so an already-mastered pin is served again, not
        # skipped. Every re-entry to NODE_SELECT (post-probe, post-help) passes
        # through here, so this one branch covers all paths; the session still ends
        # via the max_items cap in _do_branch_decision (or the child's stop).
        if self._pinned_node is not None:
            ctx.current_node_id = self._pinned_node
            ctx.state = FSMState.PATTERN_SELECT
            return ("", True)
        # W3.3 §6 G7 (2026-09-02): graduation is two-factor -- BKT proposes at the
        # threshold, a transfer probe disposes -- but two routes left a node at
        # >= threshold with NO probe on record: _do_branch_decision checks the
        # session cap before probe_due, and a child may say "stop" on the probe
        # itself. Such a node then left the fringe unconfirmed for 14 days. So the
        # first NODE_SELECT of a session probes ONE such node before anything else
        # (one per session: a backlog drains across sessions rather than opening a
        # lesson with a run of check questions). A store without has_clean_probe
        # (test fakes) answers None, never False, so nothing is deferred there.
        if not ctx.deferred_probe_done:
            ctx.deferred_probe_done = True
            for nid in sorted(ctx.mastery):
                if (nid in self._curriculum and is_mastered(ctx.mastery[nid])
                        and self._safe_store("has_clean_probe", nid) is False):
                    ctx.current_node_id = nid
                    ctx.items_since_probe = 0
                    ctx.probe_variant = 0
                    ctx.probe_first_correct = None
                    ctx.probe_response_log_id = None
                    ctx.probe_retry_response_log_id = None
                    ctx.state = FSMState.PROBE_PRESENT
                    return ("", True)
        graph = {nid: n.get("prerequisites", []) for nid, n in self._curriculum.items()}
        # R11 micro-learning: interleave among ready concepts + inject spaced review of
        # mastered-but-stale nodes (makes the FORGETTING_SUSPECT probe path reachable).
        stale_mastered = {
            nid for nid, p in ctx.mastery.items()
            if is_mastered(p) and _is_stale_mastery(ctx.mastery_updated_at.get(nid))
        }
        next_node = select_next(
            graph, ctx.mastery,
            stale_mastered=stale_mastered,
            current=ctx.current_node_id,
            items_completed=ctx.items_completed,
            rng=self._rng,
        )
        if next_node is None:
            ctx.state = FSMState.SESSION_END_COMPLETE
            # E2.1: subject-aware (was hardcoded "fractions" — same bug class A7 fixed
            # for the system prompt; a science session used to end on "fractions").
            return (f"Well done — you've mastered all the {self._subject} concepts for today! Great work.", False)
        ctx.current_node_id = next_node
        ctx.state = FSMState.PATTERN_SELECT
        return ("", True)

    def _do_pattern_select(self) -> tuple[str, bool]:
        ctx = self._ctx
        patterns = ["pattern_problem_first", "pattern_read_then_question", "pattern_state_and_challenge"]
        ctx.current_pattern = self._rng.choice(patterns)
        ctx.state = FSMState.PRESENT
        return ("", True)

    def _do_present(self) -> tuple[str, bool]:
        ctx = self._ctx
        ctx.unreadable_streak = 0  # A9: fresh question, fresh streak
        ctx.last_explanation = ""  # R12.4: fresh question — variety/elaborate context resets
        ctx.elaborate_count = 0
        ctx.elaborate_steps_grid = None  # "show human working": stale grid must not linger
        ctx.elaborate_method_card = None  # explain-mode: stale card must not linger either
        ctx.elaborate_card_diagram_len = 0
        ctx.working_shown = False         # new question -- the working may be offered again
        ctx.item_observed = False         # W3.3 §3.3: fresh item, first attempt will be observed
        ctx.working_shown_item_id = None
        node = self._curriculum[ctx.current_node_id]
        item = self._sample_item(ctx.current_node_id)
        if item is not None:
            # Checkable item: present the problem verbatim so it matches its ground truth.
            ctx.current_item = item
            ctx.current_question = item.problem
            ctx.state = FSMState.AWAIT_ANSWER
            hint = item.format_hint or self._answer_format_hint(item.answer_type)
            ctx.question_display = f"{item.problem} {hint}".rstrip()
            return ("", False)
        # Fallback: LLM-generated question (nodes without a bank / legacy callers).
        ctx.current_item = None
        passage = resolve_grounding(node.get("grounding", {}), self._grounding_cfg)
        system_text = self._render_system_prompt(node["label"], passage)
        pattern_text = self._render_template(ctx.current_pattern, node, passage)
        question = self._llm([
            {"role": "system", "content": system_text},
            {"role": "user", "content": pattern_text},
        ])
        ctx.current_question = question
        ctx.state = FSMState.AWAIT_ANSWER
        hint = self._answer_format_hint(node.get("answer_type", ""))
        ctx.question_display = f"{question} {hint}".rstrip()
        return ("", False)

    # ── Item / answer-spec helpers ──────────────────────────────────────────────

    def _sample_item(self, node_id: str):
        """Draw a checkable item for *node_id*, or None when no bank covers it."""
        if self._item_bank is not None and self._item_bank.has(node_id):
            return self._item_bank.sample(node_id)
        return None

    def _answer_spec(self, node: dict) -> tuple[str, str, str]:
        """(answer_type, checker, ground_truth) — from the current item if set, else node."""
        item = self._ctx.current_item
        if item is not None:
            return item.answer_type, item.checker, item.answer
        return (
            node.get("answer_type", "free_text"),
            node.get("checker", "none"),
            node.get("expected_answer", ""),
        )

    def _do_await_answer(self, inp: str | None) -> tuple[str, bool]:
        ctx = self._ctx
        if inp is None:
            return ("", False)
        stripped = inp.strip()
        # Learner requests help (explicit, or A21: "I don't know" / a clarifying
        # question — a declared-confusion signal, not a wrong answer to score).
        answer_type = self._answer_spec(self._curriculum[ctx.current_node_id])[0]
        if _is_help_request(stripped) or _is_dont_know_or_question(stripped, answer_type):
            ctx.help_n = 1
            ctx.help_modalities_used = []
            ctx.help_by_node[ctx.current_node_id] = True
            ctx.state = FSMState.HELP_MODALITY_SELECT
            return ("", True)
        # Learner wants to stop
        if _is_stop(stripped):
            ctx.state = FSMState.SESSION_END_BY_LEARNER
            return ("OK, see you next time!", False)
        ctx.current_answer = stripped
        ctx.state = FSMState.SCORE
        return ("", True)

    def _wrong_form(self, answer_type: str, outcome) -> str | None:
        """A re-ask when the question names the bottom number and a correct amount
        came with another one, such as the question's own fraction typed back.
        The checker is right that they are equal; it just was not what was asked."""
        item = self._ctx.current_item
        if item is None or answer_type != "fraction" or outcome.result is not CheckResult.PASS:
            return None
        asked = _ASKED_DENOMINATOR.search(item.problem)
        if not asked:
            return None
        given = re.search(r"/\s*(\d+)\s*$", outcome.extracted or "")
        if given and int(given[1]) == int(asked[1]):
            return None
        return f"That's the same amount! The question asks for {asked[1]} as the bottom number."

    def _handle_unreadable(self, answer_type: str, nudge: str | None = None) -> tuple[str, bool]:
        """A9/E2.4 shared: one unreadable (SAFE_REJECT/EXTRACT_FAIL) answer on the
        live question. Increments the per-question streak; at UNREADABLE_STREAK_CAP
        primes a fresh Help chain (NOT child-initiated — help_by_node deliberately
        not set, A5). Returns (nudge_text, cap_hit); the CALLER assigns ctx.state
        (T3.7's AST conformance test reads the literal FSMState assignments out of
        each _do_ handler body, so they must stay inline there)."""
        ctx = self._ctx
        ctx.unreadable_streak += 1
        if ctx.unreadable_streak >= UNREADABLE_STREAK_CAP:
            # 3 unreadable answers in a row on the SAME question has no exit
            # otherwise — a child who genuinely can't produce the expected shape
            # (keyboard trouble, misunderstanding "_/_") gets stuck nudging forever.
            ctx.unreadable_streak = 0
            ctx.help_n = 1
            ctx.help_modalities_used = []
            return ("", True)
        if nudge:
            return (nudge, False)
        if answer_type == "mc4":
            return ("I didn't catch a letter there — please answer with A, B, C or D.", False)
        if answer_type == "word":
            return ("Type just the one word, spelt the way you think is right.", False)
        return ("Hmm, I couldn't read a number there — give it another go.", False)

    def _do_score(self) -> tuple[str, bool]:
        ctx = self._ctx
        node = self._curriculum[ctx.current_node_id]
        answer_type, checker, ground_truth = self._answer_spec(node)
        outcome = check(
            answer_type=answer_type,
            checker=checker,
            llm_output=ctx.current_answer or "",
            ground_truth=ground_truth,
        )
        reask = self._wrong_form(answer_type, outcome)
        if reask or outcome.result in (CheckResult.SAFE_REJECT, CheckResult.EXTRACT_FAIL):
            # Couldn't read a checkable answer (blank / gibberish / malformed). Don't
            # penalise or log — re-ask the SAME question with answer-type-aware guidance.
            # (The question itself stays live via TurnResult.question / question_display;
            # no need to re-embed it in the nudge prose.)
            nudge, cap_hit = self._handle_unreadable(answer_type, reask)
            if cap_hit:
                ctx.state = FSMState.HELP_MODALITY_SELECT
                return ("", True)
            ctx.state = FSMState.AWAIT_ANSWER
            return (nudge, False)
        ctx.last_scored_correct = (outcome.result is CheckResult.PASS)
        self._log_response(
            ctx.current_node_id, ctx.current_answer,
            scored=ctx.last_scored_correct, hinted=False, outcome=outcome,
        )
        ctx.state = FSMState.BKT_UPDATE
        # Deterministic correctness feedback — the child must be told right/wrong.
        # On a wrong answer we do NOT reveal the answer here: BKT_UPDATE routes a
        # wrong unaided answer into the Help loop to work through it (note 4b).
        return (self._answer_feedback(ctx.last_scored_correct), True)

    def _make_safe_llm(self, llm_call):
        """Wrap the injected LLM so a backend failure degrades to '' instead of
        crashing the turn (which 500s the web page). Callers handle empty output
        (item bank covers questions; Help has a deterministic fallback hint).

        Two safety stages run on every LLM output before it can reach the child:
        credential-leak redaction, then the output-side content/scope gate (A13).
        Both live here — the single chokepoint every LLM response passes through.
        """
        def _safe(messages):
            try:
                out = llm_call(messages)
                out = out if isinstance(out, str) else ""
            except Exception:
                logger.warning("llm_call failed; degrading to empty output", exc_info=True)
                return ""
            # Credential-leak guard: scrub any secret-shaped string from model output
            # before it can reach the child or the transcript/logs (defence-in-depth).
            redacted = redact_credentials(out)
            if redacted != out:
                logger.warning("credential guard: redacted secret-shaped text from LLM output")

            # Output-side safety gate (A13, SAFETY §2.1/§2.2): discard + log + redirect
            # on a hard content block or off-scope drift. Never lets flagged text through.
            screened, incident = screen_output(redacted)
            if incident is not None:
                logger.warning(
                    "output guard: blocked class=%s span=%s",
                    incident.block_class.value, incident.matched_span,
                )
                try:
                    self._store.write_escalation(
                        self._learner_id,
                        f"output_blocked:{incident.block_class.value}",
                        incident.matched_span,
                        severity=SEVERITY_BY_CLASS[incident.block_class],
                        session_id=self._session_id,
                        turn_index=self._ctx.turn_index,
                        session_outcome="output_blocked",
                    )
                except Exception:
                    logger.warning("output guard: failed to persist incident row", exc_info=True)
                return NEUTRAL_REDIRECT
            return screened
        return _safe

    def _fallback_hint(self, node_id: str) -> str:
        """Deterministic hint used when the LLM is unavailable/empty — Help must
        never come back with nothing.

        Prefers the grounding passage (real explanatory text from the ZIM) over a
        bare worked example, which is just a problem + its answer (not an
        explanation). This is a DEGRADED path — a live model gives the real
        modality-based explanation; if you see this, the backend isn't serving
        (run scripts/check_backend.py).
        """
        node = self._curriculum.get(node_id, {})
        passage = resolve_grounding(node.get("grounding", {}), self._grounding_cfg)
        if passage and passage.strip():
            snippet = passage.strip()[:400]
            return (
                "Let's look at how this works:\n"
                f"{snippet}\n"
                "Now try your question using that idea."
            )
        example = self._worked_example_for(node_id)
        if example:
            lines = example.splitlines()
            if len(lines) > 1:
                # A method card (multi-line, computed) -- render it in the CARD box,
                # not pasted into prose. 2026-08-14: two consecutive Explain-more
                # presses showed the SAME card two ways (proportional wrapped prose
                # here, monospace box on the next press). One shape, one look.
                self._ctx.elaborate_method_card = tuple(lines)
                self._ctx.elaborate_card_diagram_len = 0
                return "Let's take it one step at a time. Here's a similar one worked through 👇"
            return (
                "Let's take it one step at a time. Here's a similar question and its "
                f"answer to compare with:\n{example}\n"
                "Look at how the answer comes from the numbers, then try yours the same way."
            )
        return (
            "Let's take it one step at a time — read the question again and try just "
            "the first part. You can do this!"
        )

    @staticmethod
    def _answer_format_hint(answer_type: str) -> str:
        """A small, kid-friendly cue for the expected answer SHAPE, from the KNOWN
        answer type (deterministic — not LLM-guessed; it must match the verifier)."""
        return {
            "fraction": "(answer like _/_)",
            "mc4": "(answer with a letter: A, B, C or D)",
            "int": "(answer with a number)",
            "decimal": "(answer with a number)",
            "expression": "(answer like 2x + 6)",
            "word": "(type the one word)",
        }.get(answer_type, "")

    @staticmethod
    def _strip_trailing_questions(text: str) -> str:
        """Drop trailing question lines a model appends to a Help explanation.

        The FSM owns the single practice question; a tacked-on "… = ?" (often with a
        trailing emoji, so it doesn't even end in '?') makes it unclear which to
        answer. Remove trailing blank/question-bearing lines, keeping the prose +
        completed worked example.
        """
        lines = text.rstrip().split("\n")
        while lines and (not lines[-1].strip() or "?" in lines[-1]):
            lines.pop()
        return "\n".join(lines).rstrip()

    def _answer_feedback(self, correct: bool) -> str:
        """Short, warm, deterministic right/wrong feedback for a scored answer.

        On wrong we don't reveal the answer — the Help loop (entered from
        BKT_UPDATE) works through it instead.
        """
        if correct:
            return self._rng.choice(PRAISE_VARIANTS)
        return self._rng.choice(WRONG_VARIANTS)


    # ── Help loop (delegates to help_loop.py, card 406) ─────────────────────

    def _do_help_modality_select(self) -> tuple[str, bool]:
        return help_loop._do_help_modality_select(self)

    def _do_help_explain(self, elaborate: bool = False) -> tuple[str, bool]:
        return help_loop._do_help_explain(self, elaborate)

    def _do_help_recheck_present(self) -> tuple[str, bool]:
        return help_loop._do_help_recheck_present(self)

    def _do_help_recheck_await(self, inp: str | None) -> tuple[str, bool]:
        return help_loop._do_help_recheck_await(self, inp)

    def _do_help_recheck_score(self) -> tuple[str, bool]:
        return help_loop._do_help_recheck_score(self)

    def _do_help_retry_decision(self) -> tuple[str, bool]:
        return help_loop._do_help_retry_decision(self)

    def _do_link_back(self) -> tuple[str, bool]:
        return help_loop._do_link_back(self)
    def _do_bkt_update(self, hinted: bool) -> tuple[str, bool]:
        ctx = self._ctx
        node = self._curriculum[ctx.current_node_id]
        correct = ctx.help_scored_correct if hinted else ctx.last_scored_correct
        p_prior = ctx.mastery.get(ctx.current_node_id, P_L0)
        bkt_params = params_for(
            node.get("answer_type", "numeric"),
            node.get("bkt_priors"),
        )
        p_new = bkt_update(p_prior, correct=correct or False, hinted=hinted, params=bkt_params)
        ctx.mastery[ctx.current_node_id] = p_new
        ctx.item_observed = True
        # R11: refresh the in-session staleness clock — a just-reviewed node must not
        # keep being re-picked as "stale" every REVIEW_EVERY_N items.
        ctx.mastery_updated_at[ctx.current_node_id] = (
            datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        try:
            self._store.update_skill_state(
                self._learner_id, ctx.current_node_id, p_new, params=bkt_params
            )
        except Exception:
            logger.warning("bkt_update: db persist failed", exc_info=True)
        if hinted:
            ctx.state = FSMState.HELP_RETRY_DECISION
        elif not correct:
            # Auto-help on a WRONG unaided answer: scaffold (explain + re-check)
            # instead of revealing the answer and advancing. Start a fresh Help
            # cycle (HELP_MODALITY_SELECT self-limits via the retry cap / modality
            # exhaustion -> LINK_BACK). Testing note 4b.
            ctx.help_n = 1
            ctx.help_modalities_used = []
            ctx.state = FSMState.HELP_MODALITY_SELECT
        else:
            ctx.state = FSMState.BRANCH_DECISION
        return ("", True)

    def _do_branch_decision(self) -> tuple[str, bool]:
        ctx = self._ctx
        ctx.items_completed += 1
        if self._max_items is not None and ctx.items_completed >= self._max_items:
            # R11 micro-session: bite-sized by design — end on a high note, not exhaustion.
            ctx.state = FSMState.SESSION_END_COMPLETE
            return ("That's a great session — see you next time!", False)
        ctx.items_since_probe += 1
        mastery = ctx.mastery.get(ctx.current_node_id, 0.0)
        probe_due = (ctx.items_since_probe >= PROBE_EVERY_N) or (mastery >= DEFAULT_MASTERY_THRESHOLD)
        if probe_due:
            ctx.items_since_probe = 0
            ctx.probe_variant = 0
            ctx.probe_first_correct = None
            ctx.probe_response_log_id = None
            ctx.probe_retry_response_log_id = None
            ctx.state = FSMState.PROBE_PRESENT
        else:
            ctx.state = FSMState.NODE_SELECT
        return ("", True)

    # ── Probe loop ────────────────────────────────────────────────────────────

    # ── Parent ack ────────────────────────────────────────────────────────────


    # ── Probe loop (delegates to probe_loop.py, card 406) ───────────────────

    def _do_probe_present(self) -> tuple[str, bool]:
        return probe_loop._do_probe_present(self)

    def _do_probe_await_answer(self, inp: str | None) -> tuple[str, bool]:
        return probe_loop._do_probe_await_answer(self, inp)

    def _do_probe_score(self) -> tuple[str, bool]:
        return probe_loop._do_probe_score(self)

    def _do_probe_classify(self) -> tuple[str, bool]:
        return probe_loop._do_probe_classify(self)
    def _handle_parent_ack(self, inp: str) -> TurnResult:
        ctx = self._ctx
        if inp.strip().lower() in ("end", "stop", "finish"):
            ctx.state = FSMState.SESSION_END_BY_PARENT
            return TurnResult(state=ctx.state.value, text="Session ended. Thank you.", done=True, escalated=False)
        # resume
        ctx.state = FSMState.NODE_SELECT
        return TurnResult(state=ctx.state.value, text="Welcome back. Let's continue.", done=False, escalated=False)

    # ── Template helpers ──────────────────────────────────────────────────────

    def _load_template(self, name: str) -> str:
        if name not in self._templates:
            path = self._prompt_dir / f"{name}.md"
            raw = path.read_text(encoding="utf-8")
            # Strip YAML front matter (--- ... ---\n)
            if raw.startswith("---"):
                end = raw.index("---", 3)
                raw = raw[end + 3:].lstrip("\n")
            self._templates[name] = raw
        return self._templates[name]

    def _render_template(
        self, name: str, node: dict, passage: str,
        worked_example: str = "", question: str = "",
        previous_explanation: str = "",
    ) -> str:
        tmpl = self._load_template(name)
        scaffold = ""
        if self._scaffold_dir is not None:
            scaffold = load_visual_scaffold(self._scaffold_dir, self._subject, node.get("label", ""))
        return (
            tmpl
            .replace("{{concept}}", node.get("label", "fractions"))
            .replace("{{answer_type}}", node.get("answer_type", "fraction"))
            .replace("{{grounding_passage}}", passage)
            .replace("{{worked_example}}", worked_example or "a simple example with small numbers")
            .replace("{{question}}", question or "the question they're working on")
            .replace("{{previous_explanation}}", previous_explanation or "(none yet — this is the first explanation)")
            .replace("{{visual_scaffold}}", scaffold)
            .replace("{{learner_register}}", learner_register(self._year_level))
        )

    def _build_steps_grid_if_eligible(self) -> StepGrid | None:
        """"Show human working": build a deterministic step grid for the
        current item's problem text, or None if the node's shape isn't
        step-eligible (plain non-negative addition/subtraction/integer
        multiplication/division so far -- Phase 1/2/3/4). Uses
        ctx.current_item.problem when a real item is live (the normal
        case), falling back to ctx.current_question for the legacy
        LLM-generated-question path (which never matches any extraction
        regex anyway, since that text isn't one of our own f-string
        phrasings -- returns None there, same as any other ineligible
        node).

        Division's `ending` is derived from the item's answer_type
        (2026-07-24 rebuild): "decimal" -> continue past the given
        precision into synthesized decimal places; "fraction" -> a mixed
        number remainder (only reachable for problems matching the
        division regex in the first place, so this never collides with
        the pilot's OWN plain fraction-arithmetic content, which has a
        different problem-text shape); anything else -> plain "R n"
        remainder notation. build_long_division_steps can still raise
        ValueError (a "decimal" ending that doesn't terminate within the
        synthesized-digit cap) -- caught here as "not eligible", same
        contract as every other ineligible shape."""
        ctx = self._ctx
        item = ctx.current_item
        problem = item.problem if item is not None else (ctx.current_question or "")
        add_operands = extract_addition_operands(problem)
        if add_operands is not None:
            return build_addition_steps(*add_operands)
        sub_operands = extract_subtraction_operands(problem)
        if sub_operands is not None:
            return build_subtraction_steps(*sub_operands)
        mult_operands = extract_multiplication_operands(problem)
        if mult_operands is not None:
            return build_multiplication_partial_products_steps(*mult_operands)
        # Phases A+B (2026-08-11): the two multiplication shapes the plain
        # integer extractor deliberately refuses. Each extractor rejects what
        # the others accept, so the order among these three is not load-bearing
        # -- they are listed after the integer case only for readability.
        dec_mult_operands = extract_decimal_multiplication_operands(problem)
        if dec_mult_operands is not None:
            return build_multiplication_decimal_steps(*dec_mult_operands)
        signed_mult_operands = extract_signed_multiplication_operands(problem)
        if signed_mult_operands is not None:
            return build_signed_multiplication_steps(*signed_mult_operands)
        # Phase C: signed add/sub -- either operand negative, or a subtraction
        # whose result goes negative. Runs after the plain add/sub extractors
        # above, which keep every case they already handle.
        signed_add_operands = extract_signed_addition_operands(problem)
        if signed_add_operands is not None:
            return build_signed_addition_steps(*signed_add_operands)
        div_operands = extract_division_operands(problem)
        if div_operands is not None:
            answer_type = item.answer_type if item is not None else "int"
            ending = "decimal" if answer_type == "decimal" else "fraction" if answer_type == "fraction" else "remainder"
            try:
                return build_long_division_steps(*div_operands, ending=ending)
            except ValueError:
                return None
        return None

    def _worked_example_for(self, node_id: str) -> str:
        """A solved example string for the worked-example slot in Help/transfer prompts.

        Prefers a node-authored `worked_example`; else a solved item from the bank (excluding
        the live question so its answer isn't revealed); else "".

        explain-mode (2026-08-12): when that sibling item carries a computed
        `method_steps` card (Type 2/4), its lines replace the bare "(Answer: X)"
        string -- the LLM is handed an actual method to narrate/build on instead
        of a fact with no derivation (docs/design/explain_mode_design.md §4a/b,
        the root cause of the maintainer-reported "not much explanation" gap).
        Deliberately still a SIBLING draw, never the live item -- this function
        feeds BOTH the first (non-elaborate) Help explanation and
        help_elaborate.md, and the live answer must never leak on the first
        Help press. The live item's OWN card is used only by the elaborate
        bare-card path in `_do_help_explain`, which runs after the child has
        already answered.
        """
        node = self._curriculum.get(node_id, {})
        if node.get("worked_example"):
            return str(node["worked_example"])
        if self._item_bank is not None:
            live = self._ctx.current_item
            cur_id = getattr(live, "id", None)
            live_text = (getattr(live, "stem", None) or getattr(live, "problem", "")) if live else ""
            # Exclusion by id is NOT enough (found 2026-08-19): generator-backed
            # sources mint a fresh id per draw, so on a small mc domain the
            # "sibling" is routinely the SAME question -- and the help templates
            # then work the child's own question "through to its final answer".
            # The leak was masked while max_tokens=400 truncated explanations
            # before the reveal. Retry for different CONTENT; a domain so small
            # that every draw collides gets NO worked example rather than a
            # solved copy of the live question.
            live_choices = {
                str(c).strip().lower() for c in (getattr(live, "choices", None) or ())
            }
            for _ in range(8):
                ex = self._item_bank.example(node_id, exclude_id=cur_id)
                if ex is None:
                    break
                ex_text = getattr(ex, "stem", None) or ex.problem
                if live_text and ex_text == live_text:
                    continue
                # A different QUESTION is not enough (maintainer, CRITICAL,
                # 2026-08-20): on a small mc domain the sibling's options
                # overlap the live ones, and a worked sibling that classifies
                # "methane -> COVALENT" has answered a live question whose
                # correct choice is methane. The sibling's choice set must be
                # DISJOINT from the live one; a pool too small to allow that
                # gets NO worked example rather than a keyed one.
                ex_choices = {
                    str(c).strip().lower() for c in (getattr(ex, "choices", None) or ())
                }
                if live_choices and ex_choices and (live_choices & ex_choices):
                    continue
                # A spelling sibling's sentence can hold the live word spelt right
                # ("The train went throgh..." while the child is asked for "train"),
                # and the fallback hint shows the sibling as it is.
                if getattr(live, "answer_type", "") == "word" and _names_word(
                        f"{ex_text} {ex.answer}", str(getattr(live, "answer", ""))):
                    continue
                if getattr(ex, "method_steps", None):
                    return "\n".join(ex.method_steps)
                return f"{ex.problem} (Answer: {ex.answer})"
        return ""

    def _render_system_prompt(self, concept: str, passage: str) -> str:
        tmpl = self._load_template("system_prompt")
        return (
            tmpl
            .replace("{{concept}}", concept)
            .replace("{{grounding_passage}}", passage)
            .replace("{{subject}}", self._subject)
            .replace("{{scope_line}}", self._scope_line)
            # The system prompt renders through its OWN path, not
            # _render_template -- adding a slot to one and not the other would
            # send the model a literal "{{learner_register}}".
            .replace("{{learner_register}}", learner_register(self._year_level))
        )

# Deferred imports: help_loop and probe_loop import FSMState (and other constants)
# from this module, so they cannot be imported at the top of this file without a
# cycle. They are only needed at call time inside the delegating methods above.
from mentar.dialogue import help_loop, probe_loop  # noqa: E402
