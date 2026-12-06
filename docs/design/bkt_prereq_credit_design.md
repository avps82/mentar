---
type: Mentar Design Doc
title: "BKT G4 — no credit transfer along the prerequisite graph (research)"
description: "Survey of prerequisite-aware knowledge tracing for W3.3 §6 G4: a Year 6 success grants its Year 5 prerequisite nothing, though select_next walks the same graph. Maps the approach families, checks each against a 934-node hand-authored graph with no fitted data, and recommends the one that fits — a bounded graph-aware prior adjustment on the existing BKT recurrence, with the probabilistic upgrade path named."
tags: [design, bkt, mastery, prerequisite-graph, knowledge-tracing, research, pending-decision]
status: "DRAFT — research survey + recommendation; report only, no code on this card (399)"
generated: { by: "turnstone (handoff card 399)", at: "2026-12-06T03:00:00Z" }
sources: >
  docs/design/W3.3_bkt.md §6 G4 (the gap), §2 (priors), §3 (the recurrence);
  src/mentar/engine/bkt.py (bkt_update, BktParams, P_L0, HINT_DISCOUNT);
  src/mentar/engine/fringe.py (outer_fringe, select_next, the prerequisite
  Graph); docs/design/bkt_forgetting_design.md (the companion G2+G3 pass);
  Corbett & Anderson 1995; Baker, Corbett & Aleven 2008 (both already cited in
  W3.3_bkt.md §3.2); Zhang et al. 2022 survey arXiv:2201.06953;
  Nakagawa, Iwasawa & Matsuo 2019 (GKT); Tong et al. 2020 (SKT);
  Li et al. 2019 KDD (UKC); Ghosh, Heffernan & Lan 2020 KDD (AKT);
  Zhou, Bamler, Wu & Tejero-Cantero 2024 arXiv:2403.13179 (PSI-KT).
---

# BKT G4 — no credit transfer along the prerequisite graph (research)

**Status: DRAFT — research only.** This is the research pass `W3.3_bkt.md` §6 G4
asks for (card 399). It **writes a survey and a recommendation only; no code
changes** are made on this card. The card's own framing, kept verbatim because it
is the acceptance bar:

> *G4 — no credit transfer along the prerequisite graph.* Each skill updates in
> isolation; a Year 6 success grants its Year 5 prerequisite nothing, though
> `select_next` walks that same graph. **A real model upgrade with research behind
> it; not needed for the pilot, and getting it wrong inflates mastery.**

"Getting it wrong inflates mastery" is the constraint that decides which of the
surveyed approaches is admissible. Everything below is organized around it.

## 1. The problem (restated from W3.3 §6)

- **The model is per-skill and the graph is for selection only.** `bkt_update`
  (`bkt.py`) is a pure function of *(prior, correct, hinted, params)* for **one**
  skill. It has no argument that names any other skill. So the mastery of a
  prerequisite node is moved *only* by observations scored on that node itself.
- **The graph is already present, and already walked — for a different job.**
  `outer_fringe` and `select_next` (`fringe.py`) take a `Graph` (concept → its
  prerequisite ids) and use it to decide *what to teach next* (the outer fringe is
  "not mastered, all prereqs mastered"). That same `Graph` is the object a
  prerequisite-aware model would read *in the update*. Selection uses it; the
  posterior does not.
- **The symptom.** A child who demonstrably masters a Year 6 concept has, by the
  very meaning of the edge, evidence that the Year 5 prerequisite is *at least
  partially* in place — yet the prerequisite's stored `p_mastery` never moves from
  its own (possibly thin) history. Two directions of error are possible; the
  dangerous one is **over**-crediting: granting a prerequisite credit it has not
  *earned* can push it to the 0.85 graduation threshold on the strength of its
  *successor's* performance. That is exactly what G4 warns against, and it is the
  same "false confidence" W3.4/`PROBE_DEMOTE_MASTERY` exists to catch.

## 2. The actual shape of the graph (measured, this commit)

Before comparing literature approaches, the survey pins down the graph it must
serve, because most of the literature assumes a much denser structure than the
one shipped. Parsed from every `concepts:` entry across
`curriculum/templates/` at this commit:

| Property | Value | Consequence for G4 |
|---|---|---|
| Nodes | **934** | all hand-authored, each sets `bkt_priors:` (W3.3 §6 G1) |
| Edges | **132** | sparse — 802 of 934 nodes have **no** prerequisite |
| In-degree | **≤ 1 everywhere** | **no node has more than one prerequisite** — it is a forest of *chains*, not a DAG mesh |
| Longest chain | **7** nodes | shallow; a single credit step is cheap |
| Cross-file edges | **0** | every chain is contained within one template file |

Three consequences dominate the design:

1. **The prerequisite relation is a partial order that is actually a disjoint
   union of paths.** Any correct general mechanism *degenerates to a 1-hop chain
   walk here* — the combinatorics that make general prerequisite-aware models
   expensive (multi-parent junctions, message passing over a dense graph, EM over
   many edges) do not apply. This is the single most important fact in the survey.
2. **The graph is static and hand-authored**, like the priors. A method that
   *learns* the graph (or re-weights edges from data) would be **re-inventing an
   artifact the curriculum team already produced by hand** — and, until the
   pilot, there is no data to fit it to.
3. **Depth 7** means a credit that propagates more than one hop up a chain is
   almost certainly *indirect* evidence — and the more indirect the evidence, the
   less trustworthy the credit, which is precisely the inflation risk.

## 3. The approach families (the survey)

Four families of prerequisite-aware knowledge tracing exist. For each: what it
does, whether it needs fitted data, and the fit verdict against §2.

### 3.1 Baseline — standard BKT, skills independent (what Mentar has)

Corbett & Anderson (1995), *Knowledge Tracing: Modeling the Acquisition of
Procedural Knowledge* — the HMM each skill traces in isolation with four
parameters (prior, transition, slip, guess). The KT survey (Zhang et al. 2022,
arXiv:2201.06953) is explicit that standard BKT *"assumes each question requires
only one skill and different skills are independent of each other,"* so it
*cannot* represent prerequisites. That is the gap.

**Fit:** this is the current state; it is what G4 is *about*. The survey is not
proposing to leave it — it is proposing the *smallest* principled step out of it.

### 3.2 Probabilistic multi-skill — Dynamic BKT / DBN (the "right shape, too heavy" family)

The survey's named traditional extension that *does* address the limitation. It
lifts BKT into a dynamic Bayesian network: each skill's latent knowledge state
depends on its own previous state **and on its prerequisite skills' states**, so
a prerequisite's evidence flows into its dependants' posteriors (and, in the
Bayes rule's direction, the dependant's evidence is information about the
prerequisite). It is the *structurally honest* answer to G4 — one model, shared
probabilistic semantics, credit transfer is *exactly* the dependency the graph
asserts.

**Fit verdict — the right idea, the wrong vehicle here.** Two fatal mismatches:

- **Intractability.** The survey's own caveat: *"dynamic BKT / DBN models are
  often computationally intractable, so they may trade off prediction accuracy
  for computational efficiency."* A DBN over 934 nodes (even a 132-edge chain
  forest) is a different *scale* of object than the current one-line recurrence,
  and it moves the per-turn update off the "pure function, stdlib, no dependency"
  contract that W3.3 §1 and `bkt.py` were explicitly designed to keep.
- **It still needs data.** A DBN's transition weights between skill states are
  parameters. Fitting them is the same post-pilot `N ≥ 100` job as G1 — there is
  nothing to fit now.

**Verdict:** adopt the *semantics* (a prerequisite is evidence for its dependant
and vice-versa), not the machinery. See §4.

### 3.3 Graph-neural knowledge tracing — GKT / SKT / UKC / AKT (the "needs a training corpus" family)

This is the bulk of the modern literature and the one most often *meant* when
someone says "prerequisite-aware KT." They all put the prerequisite graph in a
**GNN** and *learn* how it should flow.

| Model | Ref | How it uses the graph | Needs |
|---|---|---|---|
| **GKT** — Graph-based KT | Nakagawa, Iwasawa & Matsuo 2019 (IEEE/WIC/ACM WI) | KCs are graph nodes, edges are dependency relations; **message passing** propagates proficiency; the graph can be given **or learned** end-to-end / from interaction stats | trained GNN weights + a **large labelled interaction corpus**; the graph itself is treated as possibly *missing* and reconstructed |
| **SKT** — Structure-based KT | Tong et al. 2020 (ICDM) | an "influence propagation view": proficiency flows along **prerequisite + similarity** edges; temporal + spatial graph feeds a recurrent model | trained GNN + RNN weights; corpus |
| **UKC** — User-Knowledge-Concept | Li et al. 2019 (KDD) | a **tripartite** user–knowledge–concept graph; models how a user's mastery of *related* concepts influences a concept; GNN + attention | trained GNN + attention; corpus |
| **AKT** — Context-aware Attentive KT | Ghosh, Heffernan & Lan 2020 (KDD) | attention over past items with a **Rasch-style** (IRT) concept embedding; models *forgetting* by attention decay — prerequisite structure is implicit in the embedding space, not explicit edges | trained attention + embedding; corpus |

**Fit verdict — categorically wrong vehicle, for three independent reasons:**

1. **They are trained, and there is nothing to train on.** The pilot has not run;
   no skill has `N ≥ 100` scored responses (W3.3 §6 G1). A GNN has no weights to
   load. The survey's own future-work note: supervised KT's defining drawback is
   *"the need for large, high-quality labeled data."*
2. **They assume a graph that is *missing or dense and to-be-learned*.** GKT
   *builds* the graph from interaction statistics; UKC/SKT treat the relation set
   as a learned/known *mesh*. Mentar's graph is the **opposite**: 100% hand
   authored, static, in-degree ≤ 1. A method that reconstructs or re-weights the
   graph would spend its whole novelty on an artifact the curriculum team already
   produced — and would have no data with which to do it.
3. **They break the hot-path contract.** Per-turn inference through a GNN (message
   passing, an attention head, a Rasch embedding lookup) is the exact class of
   "heavy/uncertain runtime dependency in the child-facing loop" that W3.3 §1
   ruled *out* when it chose Mentar's own deterministic recurrence over pyBKT.
   AGENTS.md's stdlib-only, deterministic, side-effect-free mandate for the update
   rules it out a second time.

**Verdict:** not admissible in this repo until there is a fitted corpus *and* a
decision to move the hot path off stdlib-deterministic. Recorded here so the
choice is a decision, not an omission.

### 3.4 The bridge candidate — PSI-KT (the "when data arrives, this is the one" family)

Zhou, Bamler, Wu & Tejero-Cantero (2024), *Predictive, scalable and interpretable
knowledge tracing on structured domains*, arXiv:2403.13179. **PSI-KT is a
hierarchical generative model that "explicitly models … the prerequisite structure
of knowledge"** and learns it with **scalable Bayesian inference**, *contrasted
in its own abstract with* "recent deep learning models." It is probabilistic,
interpretable, and personalizes over *a growing body of learners* — it is the
closest thing in the literature to "G4 done as a real Bayesian model over a
prerequisite structure."

**Fit verdict — the principled target, one phase away.**

- *Why it is the right target:* it is the only surveyed method that is (a)
  prerequisite-structured, (b) probabilistic rather than a GNN, and (c) designed
  for interpretability — all three things a child-facing local tutor needs. It is
  the natural post-pilot upgrade from §3.2's *semantics* (the dependency is
  probabilistic) to something computable.
- *Why not yet:* it is still a **fitted** model — it needs the pilot corpus to
  infer the learner-specific traits and the prerequisite influence. It is the
  G2+G3/G1 payoff path, not a G4 fix you can ship on hand priors.

**Verdict:** name it as the end-state; do not build it on this card.

### 3.5 The in-repo precedent — do NOT copy the probe-demote clamp

`W3.3_bkt.md` §5 already records a mechanism that *touches one skill's mastery on
behalf of another context*: the probe classify step clamps a node's `p_mastery`
to `min(p, 0.60)` on a non-clean probe, and the doc calls it "a hard clamp, not a
Bayesian update." It exists to *prevent* a node from being re-probed forever.
It is the *inverse* of G4 (it pulls mastery **down** for a safety reason) and it
is explicitly documented as **not** part of the BKT posterior. The lesson is a
boundary: any G4 mechanism must be written in the same honest way — as an
*additional, named, bounded, deterministic* adjustment with its own invariants —
not smuggled into `bkt_update`'s Bayesian core. §4 below respects that.

## 4. What fits a 934-node hand-authored graph with no fitted data

The survey's job is to say *which* fits. The answer is constrained by three hard
requirements the other cards' work already imposed:

| Requirement | Source | Kills |
|---|---|---|
| **No fitted parameters** — hand priors only, `prior_mode=1` | W3.3 §2, §6 G1 | GKT / SKT / UKC / AKT (3.3), PSI-KT (3.4, until data) |
| **Stdlib-only, deterministic, pure, no I/O** on the hot path | W3.3 §1, the `bkt.py` docstring, AGENTS.md | the GNN family (3.3), DBN inference (3.2) |
| **Never inflate** — a prerequisite must not reach graduation from its successor's record | G4's own warning | any *unbounded* or *direction-agnostic* credit rule |

That leaves a narrow, well-defined class of mechanisms, none of which is a new
model. They are all **a bounded, directed, deterministic adjustment that reads the
existing `Graph` and applies it around the existing `bkt_update`** — i.e. the
DBN's *semantics* (3.2) reduced to the shape §2 proves sufficient (a 1-hop
chain), in the in-repo honest style (3.5). Two concrete instantiations:

**Option A — Graph-aware *prior* (credit flows down the edge, the honest direction).**
A correct observation on a dependant `D` is *evidence* that its prerequisite `P`
is at least partially in place. Implement it as a **prior adjustment on `P`**,
not a posterior override: when `D` is scored correct and `P` is *not* yet
mastered, compute `P`'s next posterior from a prior of
`min(P_mastery · (1+α), 0.84)` instead of `P_mastery`, where `α ∈ (0,1)` is a
single hand-set constant (a *shipped* prior, in the same spirit as
`HINT_DISCOUNT`). Direction is **strictly dependant→prerequisite** (the edge says
`P` supports `D`, so `D`'s success is information about `P`). Bounded **above**
at the 0.84 ceiling: a prerequisite can be *nudged toward* the threshold but
**cannot cross it** on a successor's record — it still has to pass its own
transfer probe to graduate. Wrong observations on `D` grant **no** credit
(consistent with the A20 Option-B gate: wrong never earns credit, and it is
never the direction we'd credit a prereq either).

**Option B — Shared *class* prior only (the conservative floor).**
The weakest possible read of G4: instead of per-node credit, a mastered dependant
raises the **cold-start prior** of its un-initialised prerequisite from
`P_L0 = 0.10` to a higher hand-set floor. This is the *minimal* fix — it only
affects a prerequisite a child has *never touched* (so it cannot over-credit
anything a child has already earned evidence about), and it cannot push anything
past 0.85 because it only sets an *initial* value. It is the safest of the two
and the one that most literally satisfies "not needed for the pilot" (it is
cheap insurance, not a claim).

Both options share the same guardrails, which *are* the invariants an
implementation card must assert (mirroring the invariants convention of
`W3.3_bkt.md` §4):

1. **Direction.** Credit flows *only* dependant→prerequisite (a successor's
   evidence informs its prerequisite). It never flows the other way, and never
   skips a hop on the 132-edge forest except where explicitly allowed.
2. **Inflation ceiling.** No prerequisite's stored `p_mastery` is ever **written
   above 0.84** by a credit step — graduation stays an *earned, probed* event.
3. **Determinism & purity.** The adjustment is a pure function of
   *(mastery map, graph, the one new observation, one hand-set constant)*; no RNG,
   no I/O, stdlib-only — the same contract as `bkt_update`.
4. **Boundedness / monotonicity.** A credit never lowers a prerequisite; repeated
   credit is non-decreasing and converges to the 0.84 ceiling (no oscillation, no
   run-away).
5. **Orthogonality.** The credit is a *separate, named* step (its own function,
   its own test file) layered **around** `bkt_update`, never inside its Bayesian
   core (§3.5). `recompute_mastery` must replay it so history stays exact.
6. **No fitted data.** Every constant is hand-set in the same style as
   `HINT_DISCOUNT` and the §2 priors; flipping to a fitted version is the
   PSI-KT (3.4) path, gated on the pilot.

> **Recommendation.** Ship **Option B** (shared class prior) as the pilot-safe
> first step if anything ships before the pilot, and carry **Option A** (bounded
> graph-aware prior) as the real G4 fix for the implementation card, **both
> explicitly held** until (i) Pradeep ratifies the constant and (ii) the pilot
> has produced the data to validate that the credit *helps* rather than
> inflates. The survey's bottom line: **the correct approach is a bounded,
> directed, stdlib-deterministic adjustment on the existing recurrence — the
> DBN's semantics reduced to the 1-hop shape the graph already has — not any of
> the GNN/DBN machinery, all of which is gated on the same fitted corpus that G1
> and G2+G3 are gated on.**

## 5. Where a fix would land (landing points, no code)

For the implementation card, the surface an edit must touch (at this commit),
in the `bkt_forgetting_design.md` §2 style:

| # | Site | File | Role in a G4 fix |
|---|---|---|---|
| 1 | `bkt_update` | `bkt.py` | the per-skill posterior — **leave its core unchanged**; the credit wraps it, not inside it |
| 2 | the credit step (new) | `bkt.py` (or a sibling module) | a new pure function: *(mastery map, graph, observation, α) → adjusted prerequisite posterior*; bounded at 0.84 |
| 3 | `graph_from_template` / the `Graph` type | `fringe.py` | the prerequisite graph already loads here — the fix reuses the **same** `Graph` `select_next` walks, so selection and update finally agree |
| 4 | the update caller | the session FSM `bkt_update` state in the dialogue controller | persist the credit-adjusted prerequisite via the existing store path while `prior_mode=1` |
| 5 | `recompute_mastery` | `recompute_mastery.py` | replay the credit step so history stays exact (the same obligation the probe-demote clamp has, W3.3 §5) |
| 6 | invariants | a new `tests/engine/` test file | the six guardrails in §4, sandbox-runnable (no data), mutation-proved — the invariants convention |

**No change** to the schema is required by either option: both read the existing
`skill_state.p_mastery` and the existing template `prereqs:`. Option A
introduces exactly one new hand-set constant (analogous to `HINT_DISCOUNT`);
Option B reuses `P_L0` plus one new hand-set floor.

## 6. Open questions for Pradeep

1. **Do we ship anything before the pilot, or is G4 strictly post-pilot?** The
   card says "not needed for the pilot." If strictly post-pilot, this doc is the
   decision artifact and the next step is the PSI-KT (3.4) plan, not an
   implementation card.
2. **If we do ship something:** Option B (conservative floor) or Option A
   (bounded prior)? Recommendation is B-first, A as the real fix.
3. **The constant.** If A: what is `α`, and should it be *smaller* for a 2-hop
   indirect edge than a 1-hop direct one (the chain depth is 7, so this is a
   real knob, not a hypothetical)?
4. **Direction confirmation.** Confirm credit flows *only* dependant→prerequisite
   (a successor's success informs its prerequisite) and never the reverse. This
   is the single decision that makes "inflation" impossible *by construction*.

## 7. What this card deliberately did not do

Report-only, per the card. No code, no schema, no `bkt.py`/`fringe.py` edit, no
new test file. The full test suite was **not** run (the card names only
`check_doc_paths` + `ruff check .`; the full 12+ minute suite is Claude Code's
gate before any PR). This doc is the survey the acceptance criteria ask for; the
implementation is a separate card gated on the §6 decisions.
