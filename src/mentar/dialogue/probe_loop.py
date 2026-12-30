"""The proactive-probe loop's per-state handlers (pure move from
dialogue/controller.py, card 406).

Each module-level function here is the ORIGINAL body of a
`SessionController._do_probe_*` method, verbatim, with `self` renamed to
`ctrl`. The controller class keeps same-name methods that delegate one line,
so `_tick`'s dispatch, T3.7's AST conformance test, and the probe tests all
keep working unchanged.

The probe loop is where the "child input never reaches the LLM" RULE is most
concentrated: the child's probe answer (`ctx.probe_answer`) goes ONLY to the
deterministic verifier `check()` and the BKT/probe-event log; the LLM is
called in `_do_probe_present`'s fallback with a prompt built from
curriculum/worked-example content — never from the child's typed text
(SPEC §14, tests/dialogue/test_question_path_is_llm_free.py).
"""

from __future__ import annotations

import logging

from mentar.dialogue.fsm_state import FSMState
from mentar.engine.bkt import P_L0, params_for
from mentar.engine.probe_classify import ProbeClass, classify_probe
from mentar.eval.verify_numeric import CheckResult, check
from mentar.grounding import resolve_grounding

from .controller import (
    PRAISE_VARIANTS,
    PROBE_DEMOTE_MASTERY,
    _is_dont_know_or_question,
    _is_help_request,
    _is_stale_mastery,
    _is_stop,
)

logger = logging.getLogger(__name__)


def _do_probe_present(ctrl) -> tuple[str, bool]:
    ctx = ctrl._ctx
    # W3.3 §3.3: a probe item is a NEW item. If the child asks for help on it,
    # the Help loop's first re-check is the first scored attempt on this item
    # and must be observed; without this reset the flag left by the previous
    # item would skip it.
    ctx.item_observed = False
    item = ctrl._sample_item(ctx.current_node_id)
    if item is not None:
        ctx.current_item = item
        ctx.current_question = item.problem
        ctx.state = FSMState.PROBE_AWAIT_ANSWER
        hint = item.format_hint or ctrl._answer_format_hint(item.answer_type)
        ctx.question_display = f"{item.problem} {hint}".rstrip()
        return ("", False)
    ctx.current_item = None
    node = ctrl._curriculum[ctx.current_node_id]
    passage = resolve_grounding(node.get("grounding", {}), ctrl._grounding_cfg)
    system_text = ctrl._render_system_prompt(node["label"], passage)
    transfer_text = ctrl._render_template(
        "transfer_question_gen", node, passage,
        worked_example=ctrl._worked_example_for(ctx.current_node_id),
    )
    probe_q = ctrl._llm([
        {"role": "system", "content": system_text},
        {"role": "user", "content": transfer_text},
    ])
    ctx.current_question = probe_q
    ctx.state = FSMState.PROBE_AWAIT_ANSWER
    hint = ctrl._answer_format_hint(node.get("answer_type", ""))
    ctx.question_display = f"{probe_q} {hint}".rstrip()
    return ("", False)


def _do_probe_await_answer(ctrl, inp: str | None) -> tuple[str, bool]:
    ctx = ctrl._ctx
    if inp is None:
        return ("", False)
    stripped = inp.strip()
    if _is_stop(stripped):
        ctx.state = FSMState.SESSION_END_BY_LEARNER
        return ("OK, see you next time!", False)
    # Child wants help on the probe — GIVE it (enter the Help loop) rather than
    # dead-ending with a re-prompt. The probe is abandoned, but a child needing
    # help is itself useful signal, and help must never be refused. A21: "I
    # don't know" / a clarifying question route the same way.
    answer_type = ctrl._answer_spec(ctrl._curriculum[ctx.current_node_id])[0]
    if _is_help_request(stripped) or _is_dont_know_or_question(stripped, answer_type):
        ctx.help_n = 1
        ctx.help_modalities_used = []
        ctx.help_by_node[ctx.current_node_id] = True
        ctx.state = FSMState.HELP_MODALITY_SELECT
        return ("", True)
    if not stripped:
        # Keep the question on screen (the web view shows the last message).
        return ("Give it a go — what do you think?", False)
    ctx.probe_answer = stripped
    ctx.state = FSMState.PROBE_SCORE
    return ("", True)


def _do_probe_score(ctrl) -> tuple[str, bool]:
    ctx = ctrl._ctx
    node = ctrl._curriculum[ctx.current_node_id]
    answer_type, checker, ground_truth = ctrl._answer_spec(node)
    outcome = check(
        answer_type=answer_type,
        checker=checker,
        llm_output=ctx.probe_answer or "",
        ground_truth=ground_truth,
    )
    reask = ctrl._wrong_form(answer_type, outcome)
    if reask or outcome.result in (CheckResult.SAFE_REJECT, CheckResult.EXTRACT_FAIL):
        # E2.4: same re-ask treatment as _do_score/_do_help_recheck_score — an
        # unreadable probe answer must not count as a failed probe (it would
        # feed the false-confidence classifier a phantom miss).
        nudge, cap_hit = ctrl._handle_unreadable(answer_type, reask)
        if cap_hit:
            ctx.state = FSMState.HELP_MODALITY_SELECT
            return ("", True)
        ctx.state = FSMState.PROBE_AWAIT_ANSWER
        return (nudge, False)
    ctx.probe_scored_correct = (outcome.result is CheckResult.PASS)
    rid = ctrl._log_response(
        ctx.current_node_id, ctx.probe_answer,
        scored=ctx.probe_scored_correct, hinted=False, outcome=outcome,
    )
    if ctx.probe_variant == 0:
        ctx.probe_first_correct = ctx.probe_scored_correct
        ctx.probe_response_log_id = rid
    else:
        ctx.probe_retry_response_log_id = rid
    ctx.state = FSMState.PROBE_CLASSIFY
    return ("", True)


def _do_probe_classify(ctrl) -> tuple[str, bool]:
    ctx = ctrl._ctx
    mastery = ctx.mastery.get(ctx.current_node_id, 0.0)
    stale = _is_stale_mastery(ctx.mastery_updated_at.get(ctx.current_node_id))
    probe_class = classify_probe(
        first_correct=ctx.probe_first_correct or False,
        retry_correct=ctx.probe_scored_correct if ctx.probe_variant > 0 else None,
        mastery=mastery,
        # A5: child-initiated help on THIS node only — not stale from a
        # previous node, not polluted by the system's own auto-help.
        help_pressed=ctx.help_by_node.get(ctx.current_node_id, False),
        mastery_is_stale=stale,
    )
    if probe_class is ProbeClass.CLEAN_PASS:
        # Mastery confirmed -> ADVANCE (NODE_SELECT drops the mastered node from
        # the fringe). Must NOT return to BRANCH_DECISION: with mastery >= the
        # threshold, probe_due would re-fire forever (the endless-silent-probe bug).
        ctrl._log_probe_event(ctx.current_node_id, probe_class)
        ctx.state = FSMState.NODE_SELECT
        return (ctrl._rng.choice(PRAISE_VARIANTS), True)
    if ctx.probe_variant == 0:
        # SPEC §14: "The FSM runs EXACTLY ONE retry variant on a first
        # failure", and both false_confidence and forgetting_suspect are
        # asserted "only when slip is ruled out (BOTH variants failed)".
        # CLEAN_PASS returned above, so reaching here on variant 0 means the
        # first probe failed -- which is precisely when the retry is owed.
        #
        # This used to also require the provisional class to be SLIP_SUSPECT,
        # which inverted the intent (2026-08-16): the retry was given only
        # when the verdict was already benign, and SKIPPED for the two
        # serious ones. A child with mastery 0.95 and no Help who slipped
        # once was demoted 0.95 -> 0.60 and logged false_confidence on a
        # single wrong answer -- the exact "a single wrong answer can be a
        # slip" case the retry exists to disambiguate, and most likely in
        # high-mastery learners. It also corrupted the pilot's
        # false-confidence baseline (SPEC pilot goals).
        #
        # The probe_event is still written after the retry, as before.
        ctx.probe_variant = 1
        ctx.state = FSMState.PROBE_PRESENT
        return ("", True)
    # false_confidence / forgetting_suspect / slip after retry: the probe revealed
    # mastery was OVERESTIMATED. Demote below threshold so the node returns to
    # NORMAL practice (with feedback) instead of being re-probed endlessly, then
    # advance through NODE_SELECT.
    ctrl._log_probe_event(ctx.current_node_id, probe_class)
    demoted = min(ctx.mastery.get(ctx.current_node_id, P_L0), PROBE_DEMOTE_MASTERY)
    ctx.mastery[ctx.current_node_id] = demoted
    node = ctrl._curriculum[ctx.current_node_id]
    bkt_params = params_for(node.get("answer_type", "numeric"), node.get("bkt_priors"))
    try:
        ctrl._store.update_skill_state(
            ctrl._learner_id, ctx.current_node_id, demoted, params=bkt_params
        )
    except Exception:
        logger.warning("probe demote: db persist failed", exc_info=True)
    ctx.state = FSMState.NODE_SELECT
    return ("Let's practise that one a bit more.", True)
