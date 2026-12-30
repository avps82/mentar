"""The Help loop's per-state handlers (pure move from dialogue/controller.py,
card 406).

Each module-level function here is the ORIGINAL body of a `SessionController._do_*`
method, verbatim, with `self` renamed to `ctrl`. The controller class keeps
same-name methods that delegate one line, so:

  * `_tick`'s `self._do_x(...)` dispatch is untouched;
  * T3.7's AST conformance test still finds every `ctx.state = FSMState.X`
    assignment inside each handler;
  * `inspect.getsource(SessionController._do_help_explain)` still returns the
    method source (prompt-slot tests);
  * the RULE stays structurally obvious: the only child-typed value a prompt
    receives is `ctx.last_explanation` (the TUTOR's own prior output) —
    `ctx.help_answer` / `inp` are routed to the deterministic verifier, never
    into `ctrl._llm`. See tests/dialogue/test_question_path_is_llm_free.py and
    the no-reveal guards below (T3.7 / A14 / A21).
"""

from __future__ import annotations

import logging

from mentar.dialogue import persistence, text_cleanup
from mentar.dialogue.fsm_state import FSMState
from mentar.engine.bkt import (
    params_for,  # noqa: F401  (re-export for parity; used by callers importing from here)
)
from mentar.engine.explain_check import has_verified_failure, realign_algebra_blocks
from mentar.engine.probe_classify import ProbeClass  # noqa: F401  (re-export)
from mentar.engine.visual_scaffold import (
    first_diagram,
    first_diagram_is_reference_key,
    load_visual_scaffold,
)
from mentar.eval.verify_numeric import CheckResult, check
from mentar.grounding import resolve_grounding

from .controller import (
    _DIAGRAM_HAS_NUMBER_RE,
    _EXAMPLE_ANSWER_HEADING_RE,
    ELABORATE_CAP,
    ELABORATE_WORDS,
    HELP_MODALITIES,
    HELP_RETRY_CAP,
    RECHECK_PROMPT,
    _is_dont_know_or_question,
    _is_help_request,
    _is_stop,
)

logger = logging.getLogger(__name__)

MAX_EXPLAIN_ATTEMPTS = 2  # A14: bounded regeneration on a verified-wrong claim


def _do_help_modality_select(ctrl) -> tuple[str, bool]:
    ctx = ctrl._ctx
    available = [m for m in HELP_MODALITIES if m not in ctx.help_modalities_used]
    if not available:
        ctx.state = FSMState.LINK_BACK
        return ("", True)
    modality = ctrl._rng.choice(available)
    ctx.help_modalities_used.append(modality)
    ctx.current_pattern = f"help_{modality}"
    ctx.state = FSMState.HELP_EXPLAIN
    return ("", True)


def _do_help_explain(ctrl, elaborate: bool = False) -> tuple[str, bool]:
    """One Help explanation turn. With elaborate=True (R12.5, HELP_ELABORATE)
    the child asked to unpack the SAME explanation further — renders
    help_elaborate.md over the previous explanation instead of a fresh
    modality template; all the same safety guards apply.

    "Show human working" (2026-07-19): on an ELABORATE press specifically
    (never the initial Help modality explanations — maintainer's explicit
    placement ask), a step-eligible node (currently: plain non-negative
    column addition) skips the LLM entirely and renders a deterministic,
    provably-correct step grid instead — same reasoning as A14's
    verified-arithmetic guard below: an LLM asked to "show its steps" is
    exactly the failure class this project guards against, so the steps
    are computed, never composed. Non-eligible nodes fall through
    unchanged to the existing LLM-prose explanation."""
    ctx = ctrl._ctx
    # Once the WORKING (which ends in the answer) has been shown for this
    # question, a further wrong answer must not start another LLM explain
    # loop -- the child has the answer in front of them, and a fresh prose
    # explanation buries it (maintainer, 2026-08-19: "it should rehighlight
    # that the answer again"). Re-show the same deterministic working with a
    # pointing lead-in instead. Falls through to the normal path only if the
    # working genuinely cannot be rebuilt (both branches below miss).
    if not elaborate and ctx.working_shown:
        elaborate = True
    if elaborate:
        ctx.elaborate_steps_grid = ctrl._build_steps_grid_if_eligible()
        if ctx.elaborate_steps_grid is not None:
            live_id = getattr(ctx.current_item, "id", None)
            repeat = ctx.working_shown and ctx.working_shown_item_id == live_id
            ctx.working_shown = True
            ctx.working_shown_item_id = live_id
            explanation = ("Look again at the steps we worked through — the answer "
                           "is at the bottom. 👇") if repeat else "Let's see the steps! 👇"
            ctx.last_explanation = explanation
            ctx.state = FSMState.HELP_RECHECK_PRESENT
            return (explanation, True)
        # explain-mode (2026-08-12): same treatment, one tier down -- a node
        # without a step grid but whose LIVE item carries a computed method
        # card (Type 2 maths / Type 4 science) also skips the LLM on
        # Explain-more. Safe to use the LIVE item here specifically (unlike
        # _worked_example_for's deliberate sibling-draw below): the child has
        # already answered or is deep in the Help loop, so nothing is
        # leaked that isn't already resolved.
        ctx.elaborate_method_card = getattr(ctx.current_item, "method_steps", None)
        ctx.elaborate_card_diagram_len = 0
        if ctx.elaborate_method_card is not None:
            # explain-mode Phase 3a (2026-08-13): fold in the concept's
            # authored ASCII diagram, when one exists, so the bare card
            # isn't text-only for topics where a picture genuinely helps
            # (science's whole reason for this tier -- docs/design/
            # explain_mode_design.md §3 Type 4). Deterministic, LLM-free
            # extraction (first_diagram) -- same "computed, not composed"
            # posture as the card itself. Split into individual lines to
            # match the one-tuple-element-per-line convention every other
            # card/grid line already follows.
            if ctrl._scaffold_dir is not None:
                node_for_scaffold = ctrl._curriculum[ctx.current_node_id]
                scaffold = load_visual_scaffold(
                    ctrl._scaffold_dir, ctrl._subject, node_for_scaffold.get("label", "")
                )
                diagram = first_diagram(scaffold) if scaffold else None
                # Only a diagram with NO NUMBERS in it (2026-08-16, maintainer:
                # "WHERE did 352 come from??").
                #
                # The card above is THIS item's worked example. A scaffold is a
                # generic authoring instruction for the model -- its file says
                # "When writing or explaining this question, use ONE of these
                # visual structures" -- so its numbers are placeholders that can
                # never match the drawn item. Stapling one to the card showed a
                # child asked about 463 a place-value table reading 3|5|2, with
                # no hint it was a different example. Every one of the 17 maths
                # scaffolds carrying a diagram carries fixed numbers, so this was
                # not an edge case: it was every maths node that had a scaffold.
                #
                # A digit-free diagram cannot contradict the card -- a labelled
                # cell, a circuit, a story mountain -- and that is the case this
                # tier was built for (explain_mode_design.md §3 Type 4, "science's
                # whole reason"). 35 of science's 45 and 32 of english's 36 stay.
                if diagram and (
                    first_diagram_is_reference_key(scaffold)
                    or not _DIAGRAM_HAS_NUMBER_RE.search(diagram)
                ):
                    diagram_lines = diagram.splitlines()
                    ctx.elaborate_method_card = (
                        *ctx.elaborate_method_card, "", *diagram_lines
                    )
                    ctx.elaborate_card_diagram_len = len(diagram_lines)
            live_id = getattr(ctx.current_item, "id", None)
            repeat = ctx.working_shown and ctx.working_shown_item_id == live_id
            ctx.working_shown = True
            ctx.working_shown_item_id = live_id
            explanation = ("Look again at how it's solved — the answer is on "
                           "the last line. 👇") if repeat else "Let's see how it's solved! 👇"
            ctx.last_explanation = explanation
            ctx.state = FSMState.HELP_RECHECK_PRESENT
            return (explanation, True)
    else:
        ctx.elaborate_steps_grid = None  # a fresh Help round -- clear any stale grid
        ctx.elaborate_method_card = None
        ctx.elaborate_card_diagram_len = 0
    node = ctrl._curriculum[ctx.current_node_id]
    passage = resolve_grounding(node.get("grounding", {}), ctrl._grounding_cfg)
    system_text = ctrl._render_system_prompt(node["label"], passage)
    template_name = "help_elaborate" if elaborate else ctx.current_pattern
    help_text = ctrl._render_template(
        template_name, node, passage,
        worked_example=ctrl._worked_example_for(ctx.current_node_id),
        # STEM ONLY for choice questions (2026-08-19, third leak report).
        # The full problem text carries "A) velocity B) mass ..." -- and a
        # model that can see the options will identify the right one in
        # unlimited phrasings no scrub can enumerate ("Velocity: ... It is
        # a Vector."). Withhold the options and that whole failure CLASS is
        # structurally impossible: the model teaches the concept and works
        # the sibling, but cannot point at a choice it has never seen.
        question=(
            getattr(ctx.current_item, "stem", None) or ctx.current_question or ""
        ),
        previous_explanation=ctx.last_explanation,
    )
    messages = [
        {"role": "system", "content": system_text},
        {"role": "user", "content": help_text},
    ]

    explanation = ""
    for attempt in range(MAX_EXPLAIN_ATTEMPTS):
        candidate = ctrl._llm(messages)
        # Deterministic guard: small models tack a question onto the explanation
        # (e.g. "10 ÷ 5 = ? ⭐"), which collides with the FSM's single practice
        # question. Strip trailing question lines so only ONE question is live.
        candidate = text_cleanup._strip_trailing_questions(candidate or "")
        candidate = realign_algebra_blocks(candidate)
        # A backend that hits its output-token cap returns prose cut mid-
        # sentence ("Because a") with no error signal -- the maintainer saw
        # exactly that reach a child (2026-08-19). Deterministic guard: when
        # the text ends mid-word/mid-clause, trim back to the last complete
        # sentence rather than displaying the stump.
        candidate = text_cleanup._trim_truncated_tail(candidate)
        candidate = text_cleanup._normalise_llm_math(candidate)
        # No-reveal contract (SPEC/pattern templates: "do NOT give the
        # answer" -- the child must attempt the re-check themselves). The
        # model sees the live question in {{question}} and, given budget,
        # will happily finish with "Final Answer: A" (maintainer report,
        # 2026-08-19; masked while max_tokens=400 cut it off). Deterministic
        # scrub, not prompt surgery -- prompts are A18-gated.
        candidate = text_cleanup._scrub_answer_reveal(
            candidate,
            ctrl._ctx.current_item.answer_type if ctrl._ctx.current_item else "",
            str(ctrl._ctx.current_item.answer) if ctrl._ctx.current_item else "",
        )
        # Choice-name guard (maintainer, CRITICAL, 2026-08-20): for a choice
        # question, prose that NAMES any live option is classifying it --
        # "methane is covalent" answers "which is covalent?" whether the
        # model saw the options or merely picked the canonical example.
        # Deterministic: WE know the live choices even though the model does
        # not. Reject and retry; the existing fallback hint catches
        # exhaustion. Only for mc4 -- numeric answers appear legitimately
        # throughout worked arithmetic.
        # Relabel (maintainer, 2026-08-20: "the answer says iron.. when it
        # is not... maybe example's answer is a better wording"): the model
        # works the SIBLING example to its answer, and a bare
        # "Final Answer:" / "Answer:" heading reads as the answer to the
        # child's own question. Deterministic rewording, prose path only --
        # the live item's own card keeps its true "Answer:" line.
        candidate = _EXAMPLE_ANSWER_HEADING_RE.sub("The example's answer:", candidate)
        if candidate and text_cleanup._names_a_live_choice(candidate, ctrl._ctx.current_item):
            logger.warning(
                "help explanation: discarded -- names a live answer choice (attempt %d)",
                attempt + 1,
            )
            continue
        if not (candidate and candidate.strip()):
            break  # empty/unavailable — no point retrying, go to fallback
        # A14 / SAFETY §6.2 Level 2: verify arithmetic claims in the explanation
        # before it can reach the child — discard + regenerate on a verified FAIL.
        # SAFE_REJECT/EXTRACT_FAIL (unparseable) is not a failure — prose passes.
        if has_verified_failure(candidate):
            logger.warning(
                "help explanation: discarded a verified-wrong arithmetic claim (attempt %d)",
                attempt + 1,
            )
            continue
        explanation = candidate
        break

    if not (explanation and explanation.strip()):
        # LLM unavailable/empty, or every attempt had a verified-wrong claim —
        # never leave the child with no hint, and never with a wrong one.
        explanation = ctrl._fallback_hint(ctx.current_node_id)
    # R12.4/12.5: remember what was shown — the variety line in the help
    # templates and the elaborate flow both build on the previous explanation.
    ctx.last_explanation = explanation
    # (No "Q) {question}" recap prefix any more — the pending question is carried
    # structurally in TurnResult.question and stays visible in its own display
    # block; the recap prefix was what broke the old string-split display.)
    ctx.state = FSMState.HELP_RECHECK_PRESENT
    return (explanation, True)


def _do_help_recheck_present(ctrl) -> tuple[str, bool]:
    ctx = ctrl._ctx
    # ONE question at a time: re-try the SAME question the child is on (kept
    # visible via TurnResult.question), rather than posing a new, different one.
    # Show the expected answer SHAPE so the child knows how to reply.
    answer_type, _, _ = ctrl._answer_spec(ctrl._curriculum[ctx.current_node_id])
    hint = ctrl._answer_format_hint(answer_type)
    if ctx.current_item is not None or ctx.current_question:
        ctx.state = FSMState.HELP_RECHECK_AWAIT
        ctx.question_display = f"{ctx.current_question} {hint}".rstrip()
        return (RECHECK_PROMPT, False)
    ctx.current_item = None
    node = ctrl._curriculum[ctx.current_node_id]
    passage = resolve_grounding(node.get("grounding", {}), ctrl._grounding_cfg)
    system_text = ctrl._render_system_prompt(node["label"], passage)
    transfer_text = ctrl._render_template(
        "transfer_question_gen", node, passage,
        worked_example=ctrl._worked_example_for(ctx.current_node_id),
    )
    recheck_q = ctrl._llm([
        {"role": "system", "content": system_text},
        {"role": "user", "content": transfer_text},
    ])
    ctx.current_question = recheck_q
    ctx.state = FSMState.HELP_RECHECK_AWAIT
    ctx.question_display = f"{recheck_q} {hint}".rstrip()
    return (RECHECK_PROMPT, False)


def _do_help_recheck_await(ctrl, inp: str | None) -> tuple[str, bool]:
    ctx = ctrl._ctx
    if inp is None:
        return ("", False)
    stripped = inp.strip()
    if _is_stop(stripped):
        ctx.state = FSMState.SESSION_END_BY_LEARNER
        return ("OK, see you next time!", False)
    # R12.5: "explain more" — unpack the SAME explanation one level deeper.
    # Only meaningful while an explanation is live; bounded per Help chain so
    # a child typing "more" forever still reaches the question.
    if stripped.lower() in ELABORATE_WORDS and ctx.last_explanation:
        if ctx.elaborate_count >= ELABORATE_CAP:
            return ("Let's give the question a try now — you can do it! ✏️", False)
        ctx.elaborate_count += 1
        ctx.state = FSMState.HELP_ELABORATE
        return ("", True)
    # A help request at the re-check must NOT be scored as an answer — give
    # another Help round instead (HELP_MODALITY_SELECT self-limits once all
    # modalities are exhausted -> LINK_BACK). A21: "I don't know" / a
    # clarifying question are treated the same way.
    answer_type = ctrl._answer_spec(ctrl._curriculum[ctx.current_node_id])[0]
    if _is_help_request(stripped) or _is_dont_know_or_question(stripped, answer_type):
        ctx.help_by_node[ctx.current_node_id] = True
        ctx.state = FSMState.HELP_MODALITY_SELECT
        return ("", True)
    if not stripped:
        # Skip attempt rejected — keep the question on screen (web shows last msg).
        return ("Please give it a try — even a guess is OK!", False)
    ctx.help_answer = stripped
    ctx.state = FSMState.HELP_RECHECK_SCORE
    return ("", True)


def _do_help_recheck_score(ctrl) -> tuple[str, bool]:
    ctx = ctrl._ctx
    node = ctrl._curriculum[ctx.current_node_id]
    answer_type, checker, ground_truth = ctrl._answer_spec(node)
    outcome = check(
        answer_type=answer_type,
        checker=checker,
        llm_output=ctx.help_answer or "",
        ground_truth=ground_truth,
    )
    reask = ctrl._wrong_form(answer_type, outcome)
    if reask or outcome.result in (CheckResult.SAFE_REJECT, CheckResult.EXTRACT_FAIL):
        # E2.4: an unreadable re-check answer must get the same "couldn't read
        # that" re-ask the first ask gets — previously it scored flatly WRONG
        # against mastery/retry-count (the only scoring site with that branch
        # was _do_score; recheck and probe silently lacked it).
        nudge, cap_hit = ctrl._handle_unreadable(answer_type, reask)
        if cap_hit:
            ctx.state = FSMState.HELP_MODALITY_SELECT
            return ("", True)
        ctx.state = FSMState.HELP_RECHECK_AWAIT
        return (nudge, False)
    ctx.help_scored_correct = (outcome.result is CheckResult.PASS)
    rid = ctrl._log_response(
        ctx.current_node_id, ctx.help_answer,
        scored=ctx.help_scored_correct, hinted=True, outcome=outcome,
    )
    if rid is not None and ctx.help_modalities_used:
        # Link the Help round's modality to the response it produced.
        persistence.safe_store(
            ctrl,
            "write_help_event", ctrl._session_id, ctx.current_node_id,
            ctx.help_modalities_used[-1], rid,
        )
    if not ctx.help_scored_correct and ctx.item_observed:
        # W3.3 §3.3: a hinted WRONG on an item that already produced an
        # observation is logged (hinted=1, above) but is NOT a second BKT
        # observation -- the child is on the same problem, one hint further
        # in, so it is not independent evidence. A hinted CORRECT always
        # updates (the resolution), and so does the first attempt on an item
        # even when hinted (Help pressed before answering).
        ctx.state = FSMState.HELP_RETRY_DECISION
    else:
        ctx.state = FSMState.HELP_RECHECK_BKT_UPDATE
    return ("", True)


def _do_help_retry_decision(ctrl) -> tuple[str, bool]:
    ctx = ctrl._ctx
    if ctx.help_scored_correct:
        ctx.state = FSMState.BRANCH_DECISION
        return ("Great job! Let's keep going.", True)
    if ctx.help_n >= HELP_RETRY_CAP:
        ctx.state = FSMState.LINK_BACK
        return ("", True)
    ctx.help_n += 1
    ctx.state = FSMState.HELP_MODALITY_SELECT
    return ("", True)


def _do_link_back(ctrl) -> tuple[str, bool]:
    ctx = ctrl._ctx
    # 2026-08-20 (maintainer): after the retry cap, REVEAL the answer
    # directly instead of "ask your teacher" -- a child who has genuinely
    # tried deserves the resolution, and outsourcing it taught nothing. The
    # wording names it as the PREVIOUS question explicitly, because this
    # message renders above the NEXT question and read as if it referred to
    # it (the maintainer's own confusion, reported before a child hit it).
    item = ctx.current_item
    node = ctrl._curriculum[ctx.current_node_id]
    reveal = ""
    if item is not None and getattr(item, "checker", "none") != "none":
        ans = str(item.answer)
        if item.answer_type == "mc4" and item.choices:
            idx = "ABCD".find(ans.strip().upper())
            if 0 <= idx < len(item.choices):
                ans = f"{ans}) {item.choices[idx]}"
        why = ""
        steps = getattr(item, "method_steps", None)
        if steps and len(steps) > 2:
            why = " " + str(steps[2]).strip()
        reveal = f"The answer to that last one was: {ans}.{why}\n\n"
    elif node.get("expected_answer") and node.get("checker", "none") != "none":
        # Legacy bank-less nodes carry the truth on the node itself.
        reveal = f"The answer to that last one was: {node['expected_answer']}.\n\n"
    text = (
        f"That was a tough one — good on you for sticking with it! "
        f"{reveal}"
        "We'll practise that idea again another time. Here's a different one:"
    )
    ctx.state = FSMState.BRANCH_DECISION
    return (text, True)
