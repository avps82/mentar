---
type: Mentar Design Doc
title: "W5.5 — Phase 1 (OSS Local Edition) effort estimates, G2 input"
description: "Draft workstream-level effort estimates for Phase 1 (the OSS Local Edition) as G2 input. Derived from the project documents (cited inline), not measurements. Sizes are S/M/L in engineer-weeks for the solo-maintainer build; for the maintainer to adjust."
tags: [phase-1, estimates, planning, g2, w5.5]
status: "DRAFT — estimates for maintainer adjustment (W5.5 input to the G2 gate)"
generated: { by: "turnstone (handoff card 402)", at: "2026-11-26T17:00:00Z" }
---

# W5.5 — Phase 1 Effort Estimates (Draft)

> **Draft, by construction.** Every size below is an **estimate read off the project
> documents** (cited per workstream) — **not a measurement**. Nothing in Phase 1 has been
> built yet, so there is no actuals baseline to calibrate against. This doc is the W5.5
> input to the G2 go/no-go (`PHASE0_STATUS.md:25`): G2 = G1 + W4.2 + W5.4 + W5.5 + W5.7.
> It is intended for the maintainer to adjust, not to be treated as a commitment.

## 1. What is being estimated

- **Phase 1 = the OSS Local Edition** (`SPEC.md` §25.2): "template engine + dialogue
  framework + safety layer; a few curriculum templates; local LLM with the low-hallucination
  model from TODO #2; US / parental-consent-first rollout (lighter than EU per §17)."
- Most of that **already exists** from Phase 0 (engine, dialogue FSM, safety layer, web app,
  item banks, grounding reader — see `PHASE0_STATUS.md` changelog). Phase 1 is therefore
  mostly **productisation, compliance closure, and controlled breadth**, not a ground-up build.
- **Model pick is made** (W1.3: `gemma2:9b` mid-tier default, `gemma4:12b` capable tier,
  W1.4), so "local LLM with the low-hallucination model" is not an open workstream — it is a
  risk (kill criterion (a), `SPEC.md` §25.1) that can re-open it.

**Size scale (engineer-weeks, solo maintainer, no parallelism):**
`S ≈ 1 wk` · `M ≈ 2–4 wks` · `L ≈ 5–8 wks`. Ranges below assume one engineer and the
project's standing gate (pytest green + ruff clean + per-task accept criteria).

## 2. Gate closure — the G2 entry items (prerequisite to Phase 1, sized for completeness)

| ID | Item | Source | Size | Note |
|----|------|--------|------|------|
| G-a | **Run the pilot to G1 (P1–P5)** | `PHASE0_STATUS.md` gate snapshot | **S** (sessions) + **M** (analysis) | G0 is essentially READY (2026-06-27). The pilot itself is a few supervised single-family sessions; the *analysis* of P1–P5 thresholds is where the real effort and judgement sit. **Blocks F5/F6/F8** (they are informed by pilot data). |
| G-b | **W5.4 — COPPA post-April-2026 check** | `PHASE0_STATUS.md` W5.4 (⏳) | **S** | Research/verification, no code. The compliance-language pass against public docs was logged as still a future check (`REMAINDER_PLAN.md` §C). |
| G-c | **W4.2 — trademark step** | `PHASE0_STATUS.md` W4.2 | **S** | Licence (AGPL-3.0-only) is done and the AGPL text is pasted (REMAINDER_PLAN §C, 2026-08-12). "Trademark = separate, G2." |
| G-d | **W5.5 — these estimates** | this doc | ✅ done by card 402 | Pending maintainer adjustment. |
| G-e | **W5.7 — data flywheel posture** | `PHASE0_STATUS.md` W5.7 | ✅ DECIDED (c) per-child/per-household | No build; constrains F7. |

## 3. Phase 1 workstreams

| ID | Workstream | Size | Depends on |
|----|-----------|:----:|------------|
| F1 | Compliance closure (W5.4 + compliance-wording pass) | **S** | — |
| F2 | Public release & packaging | **M** | F1, G-a |
| F3 | Parent PIN gate | **M** | G-a |
| F4 | Retention / data-lifecycle mechanism | **M** | F1 |
| F5 | Safety hardening for broader supervised rollout | **M** | G-a, external review |
| F6 | Curriculum breadth to the shipping set | **L** | G-a |
| F7 | Household / multi-learner support | **M** | — |
| F8 | UX iteration surface | **L** | F3 |

**Total: ≈ 28 engineer-weeks, planning range 20–35** (i.e. roughly 5–9 months at
solo-maintainer pace). The spread is dominated by F6 (curriculum breadth) and F8 (UX
surface) — both are scope decisions the maintainer can trim.

### F1 — Compliance closure — **S**
W5.4's post-April-2026 COPPA re-verification plus the formal compliance-wording pass
(COPPA 2025 / GDPR-K) against the public docs that `REMAINDER_PLAN.md` §C logs as not yet
done. Documents no longer overclaim (A4), but the wording has never been formally checked.
US / parental-consent-first framing only (`SPEC.md` §17.2, §25.2). No code; the risk is
regulatory, not technical.

### F2 — Public release & packaging — **M**
The repo is still private; D6 (cloud-routine access) self-resolves on going public
(`R16_release_plan.md` wave 5 / §H). Concrete items: npm/PyPI **stale licence metadata**
fix (D2 — npm says MIT, PyPI says "TBD", both need maintainer credentials to republish);
PyInstaller binary matrix, including the **pre-AVX2 from-source build path** (W1.5 note:
stock wheels SIGILL) and the `libzim` packaging wart (A12: spotty cross-platform wheels —
kept behind the `grounding` extra deliberately); the open maintainer-gated **Windows
stop-path check** (`PHASE0_STATUS.md` "Next actions": close-the-console-window-with-X
leaving a stray process on the PyInstaller two-process build); install docs for a
non-technical parent.

### F3 — Parent PIN gate — **M**
Explicitly a Phase 1 item: "add a **parent PIN gate** to start/resume a session (child
cannot access without the parent entering a code). The same PIN gates escalation
acknowledgment" (`SPEC.md` §16). W2.6 ratified "honor + PIN phased" — Phase 0 ships the
honor system (confirm-word on parent ack, A8); the PIN is the Phase 1 half. Touches
`web/app.py` (session start/resume, `/parent/ack`), `db/store.py`, the FSM-adjacent
controller paths, and tests — safety-adjacent, so it needs the careful treatment the
other `[O]` paths got.

### F4 — Retention / data-lifecycle mechanism — **M**
Ratified 2026-07-04 (option ii): pilot retains everything, deletion = delete the `.db`
file; the **90-day rolling purge design was deferred to Phase 1** (`REMAINDER_PLAN.md`,
ratified decision 2). This workstream is the design + build of that purge mechanism (or a
documented decision not to build it — either outcome closes the C-row). Interacts with the
immutability triggers in `db/schema.sql`, so it is a real design task, not a timer.

### F5 — Safety hardening for broader supervised rollout — **M**
"Bucket D supersedes trigger list post-pilot" (`PHASE0_STATUS.md` W2.2) — i.e. the
interim hand-authored trigger list is pilot-only and must be replaced/refined from pilot
evidence. Plus: fold in the **professional safeguarding review** outcome when it lands
(handoff wording + emergency signposting — the two rollout guards, `SAFEGUARDING_REVIEW_PACKET.md`),
and close **Item C** (one fixed message for ages 6–18, `SAFETY.md` §3.5 — a gap the
curriculum waves created). **External dependency:** the review is sought pro-bono, not
funded (`SPEC.md` §3.5.1 / REMAINDER_PLAN §C), so this size assumes the review's
*requirements* are known and its *outcome* is folded in; if the review is not done by
Phase 1, this workstream shrinks (F5 → S) but the rollout stays single-family.
**Unsupervised mode is NOT in Phase 1** under any reading of the documents.

### F6 — Curriculum breadth to the shipping set — **L**
Phase 1 ships "a few curriculum templates". Today: pilot (fractions/arithmetic/science),
AU ACARA maths Y2–12, English Y2–8, science Y2–8, IN_GENERIC and SG_GENERIC maths+English
(`R16_release_plan.md` §0.2, wave 4). The remaining known queue is generic Y3/Y4 and
US_GENERIC plus a maintainer decision on the **shipping set** (which packs are public on
day one vs. community-contributed). **The cost driver is not the markdown** — each
template level needs Python **item generators with a deterministic verifier** (R16 §0.2:
"17 registry entries exist today. Full Y1–12 × 3 subjects × 3 packs is where this stops
being an afternoon"), plus scaffolds and 300-draw self-validation per the R16 wave
pattern. The verifier ceiling for Y9+ maths is already lifted (B0/sympy, wave 3), so this
is pure breadth. Sized L for one more country-generic pack + generic Y3/Y4; every
additional pack is roughly another M–L.

### F7 — Household / multi-learner support — **M**
W5.7 decided **(c) per-child / per-household** — no shared flywheel, so there is no
cross-learner modelling to build (that stays hosted-tier). What Phase 1 needs is the
*household* ergonomics: multiple learners on one device (W3.6's learner data model
exists; "multi-learner namespacing polish" is scope-cut item #3 in `SPEC.md` §25.2),
per-child profiles, and the per-household "improves from usage" story done honestly
(per-child only, per §24 #16).

### F8 — UX iteration surface — **L**
W5.1 (Option B): UX is **deferred to Phase 1 as an iteration surface, not a Phase 0
moat** (`SPEC.md` §1 / §25.1 area). Concretely available post-pilot scope: the UI rebuild
tracked as a D-task (`REMAINDER_PLAN.md`), **W6.5** Mentar-owned interactive manipulatives
and **W7.6** vetted ZIM media serving (both "POST-PILOT scoped", `media_and_interactivity.md`),
and LLM-guided onboarding (post-pilot backlog, `REMAINDER_PLAN.md` §Execution). Sized L
**if W6.5/W7.6 land in Phase 1**; if the maintainer defers those to Phase 2, F8 drops to M.
All of F8 is the "never cut" bar's *inverse* — none of it touches safety, the transfer
re-check, or the verifier.

## 4. Explicitly NOT Phase 1 (where the documents put it)

| Item | Documented home |
|------|-----------------|
| W7.5 open retrieval (title-prediction → ZIM, BM25 fallback) | **Phase 2** — "DEFERRED (Phase 2)" (`PHASE0_STATUS.md` W7.5) |
| LLM-as-judge for non-checkable domains; broader interaction patterns | **Phase 2** (`SPEC.md` §25.3) |
| Paid hosted tier, managed inference, full COPPA/GDPR-K/AI-Act machinery, EU entry | **Phase 3** (`SPEC.md` §25.4) |
| Unsupervised mode (no adult present) | Gated on the professional safeguarding review — **out of bounds on the current safety implementation** (`PHASE0_STATUS.md` G0 row; SAFETY §3.5.1) |
| Private/public MCP; LLM-guided onboarding | Post-pilot backlog (`REMAINDER_PLAN.md` §Execution) — onboarding may move to F8 |
| Full interaction-scope taxonomy | Deferred, needs maintainer ratification (A21 shipped only the v0 slice) |

## 5. Top risks to the numbers

1. **The estimates predate the pilot.** F5, F6 and F8 are deliberately sized to be
   *informed by* G1 pilot data; if the pilot changes the shipping set or the safety
   posture, those sizes move first. Kill criterion (d) (`SPEC.md` §25.1) — actuals >2×
   estimate triggers the scope-cut order — exists for exactly this.
2. **The safeguarding review is external, pro-bono, and unscheduled.** It bounds F5 and
   is the standing blocker for anything beyond the supervised single-family pilot. Its
   absence is a scheduling risk, not a scope risk: the supervised product can ship
   without it.
3. **W5.4 is unverified.** The US / parental-consent-first framing rests on a COPPA
   check that has not been run since April 2026. If the check lands differently, F1 and
   the public-launch framing (F2) both change.
4. **Curriculum breadth is the cost driver.** R16 §0.2 is explicit that generators +
   verifiers, not markdown, are where the cost lives. F6's L is the single biggest
   number in this doc and the easiest to cut by shrinking the shipping set.
5. **Solo-maintainer capacity.** Every size assumes one engineer with no parallelism and
   the standing full-suite gate. The W5.6 (e) personal-runway line is deliberately
   unset; setting it is a maintainer action that bounds this plan, not a number in it.
6. **Packaging for public distribution.** `libzim`'s spotty cross-platform wheels (A12)
   and the pre-AVX2 SIGILL path (W1.5) are known packaging hazards for a public release;
   F2's M includes contingency for both, and the Windows stop-path question is still
   open.
7. **Model re-selection.** If pilot P1–P5 quality/safety thresholds fail for
   `gemma2:9b`, kill criterion (a) raises the size ceiling once — a model change would
   re-open F6's verification batteries (every generator self-validates against the
   model's output shape) and the safety pipeline re-run rule (A18).

## 6. What would change these numbers

- **Pilot (G1) outcomes** — any P1–P5 threshold miss re-opens F5/F6 sizing and could
  trigger the §25.2 scope-cut order (cut order: W1.6 watch → W3.5 spike →
  multi-learner polish → variant bank → probe granularity; never the safety layer,
  transfer re-check, or verifier).
- **The safeguarding review landing (or being waived by a documented maintainer risk
  decision)** — F5 M ↔ S, and the only path to unsupervised mode leaving "not Phase 1".
- **The W5.4 COPPA result** — F1 and the F2 launch framing; a different reading of
  §17 could move the product toward the hosted-tier compliance burden early.
- **The shipping-set decision for F6** — each additional country/level pack ≈ another
  M–L; shrinking to pilot + one generic pack would cut F6 toward M.
- **W6.5/W7.6 (manipulatives / ZIM media) in or out of Phase 1** — F8 L ↔ M.
- **Community contribution arriving in Phase 1** — Phase 2 assumes community broadens
  templates; if contributors are real during Phase 1, F6/F8 shrink.
- **The model pick changing** (kill criterion (a)) — re-runs F6 verification + the A18
  prompt-safety re-run rule; potentially +M–L.
- **The W5.6 (e) runway line being set** — bounds total scope against a calendar/€ budget
  rather than changing per-workstream sizes.
- **The 90-day purge decision in F4** — building it vs. documenting "delete the .db" as
  the permanent answer is S vs. M respectively.
