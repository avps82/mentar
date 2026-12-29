# Mentar — Design Notes

Deeper design decisions and build contracts behind specific workstreams. Point-in-time records — not living docs; see [`../PHASE0_STATUS.md`](../PHASE0_STATUS.md) for current status.

## Workstream decisions & contracts

* [W1.2_eval_tooling](W1.2_eval_tooling.md) — Eval tooling scan (NIAH adoption).
* [W1.2b_mathtutorbench](W1.2b_mathtutorbench.md) — MathTutorBench complementary-eval assessment.
* [W2.2_escalation](W2.2_escalation.md) — Safety escalation module contract.
* [W2.2_signposting_decision_prep](W2.2_signposting_decision_prep.md) — Emergency-services signposting decision prep.
* [W3.3_bkt](W3.3_bkt.md) — BKT cold-start + hinted-win design.
* [W3.5_build_vs_adopt](W3.5_build_vs_adopt.md) — Open-TutorAI build-vs-adopt verdict.
* [W5.6_decision_prep](W5.6_decision_prep.md) — Kill-criteria decisions (distress threshold + personal runway).
* [PHASE1_ESTIMATES](PHASE1_ESTIMATES.md) — W5.5: draft Phase 1 (OSS Local Edition) effort estimates, G2 input.
* [W6.3_pilot_interface](W6.3_pilot_interface.md) — Pilot interface decision.
* [W7_grounding_reader](W7_grounding_reader.md) — Grounding / ZIM-reader design & build contract.
* [grounding_zim_reference_hermit](grounding_zim_reference_hermit.md) — Grounding reference scan (Hermit-AI + OpenZIM MCP).
* [media_and_interactivity](media_and_interactivity.md) — Media/interactivity decision (W6.5/W7.6).
* [MULTI_COUNTRY](MULTI_COUNTRY.md) — Multi-country curriculum platform design.
* [UI_REQUIREMENTS](UI_REQUIREMENTS.md) — UI rebuild requirements + build log.
* [INTERACTION_SCOPE](INTERACTION_SCOPE.md) — Child-input intent scope gap analysis.
* [FLOW](FLOW.md) — Session interaction flow (Mermaid diagrams).
* [SAFEGUARDING_REVIEW_PACKET](SAFEGUARDING_REVIEW_PACKET.md) — Packet for an external safeguarding professional review.
* [hybrid_content_architecture](hybrid_content_architecture.md) — Hand-authored + retrieval-verified hybrid content pipeline decision (ratified direction, not yet built).
* [htmx4_migration_plan](htmx4_migration_plan.md) — htmx 4 (currently beta) migration readiness check against Mentar's actual usage; monitoring only, not started.
* [topic_jump_and_practice](topic_jump_and_practice.md) — "Jump to a topic": learner/parent-chosen practice of one concept, bypassing fringe selection. SHIPPED 2026-08-18.
* [PARENT_PIN_GATE](PARENT_PIN_GATE.md) — Phase-1 parent PIN gate design (start / resume / ack): scrypt storage, no-support reset, rate limit, gated routes, `--lan`/`--expose-admin` interaction, safety-review items. REPORT ONLY (card 396).

## Reference material (logged, not designed/built)

* [comprehensive_math_templates_reference](comprehensive_math_templates_reference.md) — Basic-maths ASCII visual template dump.
* [show_human_working_layout_reference](show_human_working_layout_reference.md) — Long-division layout reference (arithmetic_steps.py polish).
* [year1_6_math_templates_reference](year1_6_math_templates_reference.md) — Year 1–6 maths visual template dump.
* [year7_12_math_templates_reference](year7_12_math_templates_reference.md) — Year 7–12 maths visual template dump.
* [year1_12_english_templates_reference](year1_12_english_templates_reference.md) — Year 1–12 English/literature visual template dump.
* [year1_12_science_templates_reference](year1_12_science_templates_reference.md) — Year 1–12 science visual template dump.
* [naplan_practice](naplan_practice.md) — NAPLAN practice section (Australia, Years 3/5/7/9): what phase 1 ships and what is not built.
