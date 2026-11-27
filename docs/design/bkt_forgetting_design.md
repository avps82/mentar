---
type: Mentar Design Doc
title: "BKT G2+G3 — wire forgets to elapsed time; one forgetting clock"
description: "Design pass for W3.3 §6 G2+G3: `forgets` is persisted but never read, and forgetting is bolted on by two mechanisms on two clocks. Proposes options for a single elapsed-time decay, each with a worked example, the exact code landing points, and the invariants a decay must keep."
tags: [design, bkt, mastery, forgetting, pending-decision]
status: "DRAFT — options + worked examples; pending Pradeep's decision on decay semantics (no code on this card)"
timestamp: "2026-11-26T15:00:00Z"
sources: >
  docs/design/W3.3_bkt.md §6 G2+G3; src/mentar/engine/bkt.py;
  src/mentar/dialogue/controller.py (STALE_MASTERY_DAYS, _is_stale_mastery,
  _do_probe_classify, _do_node_select); src/mentar/engine/fringe.py
  (REVIEW_EVERY_N, select_next, outer_fringe); src/mentar/engine/probe_classify.py;
  src/mentar/web/app.py (mastery_band, _MASTERY_BANDS);
  src/mentar/db/schema.sql (skill_state); src/mentar/tools/recompute_mastery.py;
  tests/engine/test_bkt.py §4 invariants
---

# BKT G2+G3 — wire `forgets` to elapsed time; one forgetting clock

**Status: DRAFT — decision pending.** This is the design pass `W3.3_bkt.md` §6 G2+G3
asks for. It writes options and worked examples only; **no code changes** are made on
this card (398). It needs Pradeep's decision on decay *semantics* before any
implementation card — the card's own framing: *"mastery silently dropping between
sessions is a design change; how does it show under the band contract?"*

## 1. The problem (restated from W3.3 §6)

- **G2 — `forgets` is declared, persisted, and never used.** `BktParams.forgets` exists
  (`engine/bkt.py:48`), every one of the 934 templates sets it to `0`, the DB carries
  `skill_state.p_forgets` (`schema.sql:78`), and `bkt_update` **never reads it**. Verified
  directly: `bkt_update(0.9, correct, BktParams(...,forgets=0.0))` and
  `bkt_update(0.9, correct, BktParams(...,forgets=0.5))` return the **same** value. Inside
  the model, mastery never decays.

- **G3 — forgetting is bolted on by two mechanisms on two clocks.**

  | Mechanism | Location | Clock | What it does |
  |---|---|---|---|
  | stale-mastery → `FORGETTING_SUSPECT` probe | `controller.py:128` `STALE_MASTERY_DAYS = 14`; `controller.py:359` `_is_stale_mastery` | **wall-clock days** | a mastered skill not updated in 14 days is "stale"; if it then fails its probe it is classed `forgetting_suspect` (`probe_classify.py:71`) and **demoted to 0.60** |
  | spaced-review injection | `fringe.py:63` `REVIEW_EVERY_N = 4`; `fringe.py:89` | **items completed** | every 4th completed item, `select_next` injects a mastered-but-stale node so the probe path can fire |

  Two (really three) notions of forgetting, no shared clock, and the review cadence is
  **item-counted, not interval-based**: one long session and a return after a fortnight get
  the same review schedule. There is no SM-2/Leitner scheduler anywhere.

  **G2+G3 are one piece of work**: wire `forgets` to elapsed time, then fold the two
  external mechanisms into that one clock.

## 2. Where mastery is read / changed (the surface a decay must touch)

| # | Site | File:line | Role |
|---|---|---|---|
| 1 | `bkt_update` (pure) | `engine/bkt.py:77` | the only writer of the posterior; **ignores `forgets` today** |
| 2 | outer-fringe / `is_mastered` | `engine/fringe.py:29` / `:37` | a node ≥ 0.85 leaves the fringe ("left the fringe") |
| 3 | `select_next` | `engine/fringe.py:66` | reads `ctx.mastery` (stored value); `stale_mastered` passed in; `REVIEW_EVERY_N` gate at `:89` |
| 4 | `stale_mastered` build | `controller.py:1242` | `{nid for nid,p in ctx.mastery if is_mastered(p) and _is_stale_mastery(updated_at)}` |
| 5 | `_is_stale_mastery` | `controller.py:359` | `(now - updated_at).days > 14`; null-safe (missing/unparseable → not stale) |
| 6 | probe classify → demote | `controller.py:2035` / `:2081` | `stale=_is_stale_mastery(...)` feeds `classify_probe`; a non-clean probe sets `p_mastery = min(p, 0.60)` |
| 7 | band display | `web/app.py:2407` / `:2398` | `mastery_band(p)` maps a value to 5 bands; **no surface prints a raw %** |
| 8 | `_do_bkt_update` | `controller.py:1520` | `p_prior = ctx.mastery.get(nid, P_L0)`; writes `p_new` back; refreshes the staleness clock `mastery_updated_at` |
| 9 | schema | `schema.sql:71` | `p_mastery`, the four `p_*` param columns (`p_forgets:78`), `updated_at:80` (the existing elapsed-time anchor) |
| 10 | replay | `tools/recompute_mastery.py:99` | replays `response_log` → `bkt_update` + probe-demote clamps; **has no notion of decay** |

`updated_at` already exists per skill row and is already the input to `_is_stale_mastery` —
it is the natural elapsed-time anchor a decay would use.

## 3. Invariants a decay must keep (the §4 list, in view)

The card says to keep `tests/engine/test_bkt.py` §4 in view. The ones a decay interacts
with:

- **Band contract (§5, `web/app.py:2398`).** No UI prints a raw `%`. Every surface renders a
  **band** from `mastery_band`: `≥0.85 Got it · ≥0.60 Almost there · ≥0.40 Getting there ·
  ≥0.20 Just starting · ≥0.0 Just beginning`. **Decay is therefore always *visible through
  a band step*, never as a raw number.** A decay that drops a stored `0.92` to `0.597` reads
  as a one-band drop `Got it → Almost there`, not `92% → 60%`. The band contract is what
  makes "mastery silently drops between sessions" *less* jarring than a raw % would be —
  but it is still a band the child/parent sees move **down on its own**, which is the
  decision this card is about.
- **`0.85` is the top-of-band AND the graduation threshold** (`fringe.py:20`). A node that
  decays below `0.85` stops being "mastered" — it **re-enters the fringe** and its
  dependants re-lock. That is a real scheduling consequence, not just a display one.
- **`PROBE_DEMOTE_MASTERY = 0.60`** (`controller.py:414`) is the "Almost there" floor and the
  probe-demote clamp. A decay floor should relate to this (see §6 D3).
- **Seeding at `P_L0 = 0.10`** (`bkt.py:22`): an uninitialised skill starts at `0.10`, never
  `0.0`. A decay must not drive a value *below* its floor, or a correct answer can no longer
  rescue it (the degenerate-zero bug §4.4 guards).
- **§4.2 / §4.8 (direction + no-rise-on-wrong)** are properties of the *update*
  (`bkt_update`), not of decay. Decay only ever moves a value **down** (toward the floor), so
  it does not create a "mastery rose on a wrong answer" case — but it is a *separate*
  downward path the tests do not currently cover.
- **Replayability.** `recompute_mastery` is the source of truth for "does stored == replay?"
  (`tools/recompute_mastery.py:150`). **If decay becomes part of the model, the replay must
  learn it too** or the two drift exactly as B1 (params never persisted) did.

## 4. Options

All options apply the *same* elapsed-time idea; they differ in **where the decay is applied**
(read-time vs persisted) and **how the two external clocks are folded in**.

### Option A — read-time decay (pure, no storage change)  ← recommended starting point

Add a pure decay to the BKT module and apply it at the **read sites only** (band display,
fringe selection, review/probe scheduling). The **stored** `p_mastery` is untouched, so the
§4 update invariants hold on the stored value and there is **no schema change**.

```
decayed = floor + (stored − floor) · exp( −days_elapsed / T )
days_elapsed = (now − skill_state.updated_at) in days
floor       = P_FORGET_FLOOR      (see §6 D3; the degenerate-zero guard)
T           = T_class            (elapsed-time constant, per skill class — the key knob, §6 D4)
```

The decayed value is the "effective mastery"; the stored value is the BKT posterior.

**Worked example** (reference `floor = P_L0 = 0.10`, `T = 14` — the *current*
`STALE_MASTERY_DAYS`, used only to size the effect; `T` is a decision, §6 D4):

A **numeric** skill stored at `p_mastery = 0.92` ("Got it") after its last update:

| days since update | decayed (floor 0.10, T=14) | band shown |
|---|---|---|
| 0 (just practiced) | 0.920 | **Got it** |
| 3 | 0.762 | Almost there |
| 7 | 0.597 | Getting there |
| 14 | 0.402 | Getting there |
| 21 | 0.283 | Just starting |
| 35 | 0.167 | Just beginning |

So under these reference parameters a child who practiced a skill once and comes back
**three weeks later sees it at "Just beginning"** — the stored value is still `0.92` but the
effective one has decayed almost to the floor. *This is deliberately shown to be aggressive:*
`T = 14` is a placeholder equal to the existing staleness window, and the whole point of the
decision is how fast the band is allowed to drift down. A longer `T` (e.g. 42) slows it to
`0.92 → 0.85` over 14 days; a higher floor (e.g. `0.40`) caps it at "Getting there". Both are
Pradeep's to set.

**Where the code would land (Option A):**

| Change | File | Detail |
|---|---|---|
| + pure decay | `engine/bkt.py` | `def decay_mastery(stored, updated_at, *, now, T, floor=P_L0) -> float` — stdlib, no I/O, mirroring `bkt_update`'s purity; re-exports a `P_FORGET_FLOOR` |
| + shared T/floor | `engine/bkt.py` (or `fringe.py`) | per-class `T` map keyed by `answer_type` (mc4 vs numeric), one home like `DEFAULT_MASTERY_THRESHOLD` already is (`probe_classify.py:28`) |
| ~ read for display | `web/app.py` | `_current_node_mastery` / `_subjects_progress` / progress-map call `mastery_band(decayed)` — the band drifts down over the gap |
| ~ read for selection | `controller.py:1239` | build `ctx.mastery` effective view = decayed values before `select_next`; a decayed-below-0.85 node re-enters the fringe |
| ~ single clock | `controller.py:1242` + `fringe.py:89` | `stale_mastered` and the review trigger both derive from the **same decayed value / same elapsed time** (see §5 — this is the "fold into one clock" step) |
| ~ read for probe | `controller.py:2038` | `stale = …` uses the decayed value (or equivalently `decayed < threshold`), so the `forgetting_suspect` window is the same clock, not a separate `14` constant |
| + tests | new pure-decay test file (does not exist yet) | pure-decay invariants: monotone non-increasing, bounded `≥ floor`, `days=0 → stored`, determinism, `floor` never crossed; plus a band-step test (decay across a boundary moves exactly one band) |

**Why A is the recommended starting point.**
- The stored value stays a pure BKT posterior → every existing §4 update invariant still
  passes *unchanged*; decay is a new, separately-testable pure function.
- No schema change, no migration, no risk to `recompute_mastery` (it replays the *stored*
  value, which is now exactly the BKT posterior again).
- Deterministic and seed-replayable (A19): the only new input is `now − updated_at`, both
  already available.

**Costs / open points of A.**
- Dual representation: stored (posterior) vs effective (decayed). Every reader must decide
  which it wants — that is the discipline the landing table above is meant to pin down.
- `recompute_mastery` is unchanged (good) *but* it then can never "explain" a decayed
  display value (fine — it was never meant to; it explains the stored posterior).

### Option B — persisted decay (rewrite the stored value at session start)

Same formula as A, but at the start of a session (first `NODE_SELECT`), **rewrite
`skill_state.p_mastery`** to the decayed value via the existing `store.update_skill_state`
path, and bump `updated_at`. Thereafter stored == effective (one value).

**Worked example:** the same skill, but the rewrite happens *once*, when the child returns
on day 21: stored `0.92` → rewritten to `0.283` ("Just starting"), `updated_at` → today. From
then the value only moves on new observations; the band shows "Just starting" from the moment
the session opens (no mid-session drift).

**Where the code would land (Option B):** A's changes, **plus**
| Change | File | Detail |
|---|---|---|
| + session-start decay pass | `controller.py` (first `NODE_SELECT` of a session, where the G7 deferred-probe hook already runs) | for each `skill_state` row, `new = decayed`; if `new` differs by > ε, `update_skill_state(new, params)` and set `updated_at` |
| + replay must decay | `tools/recompute_mastery.py` | the replay must fold in the decay that a session-start would have applied, or stored ≠ replay again (the B1 failure mode, but for decay) |
| + tests | new session-start decay test file (does not exist yet) | session-start rewrite idempotent within a session; replay-after-decay still matches |

**Why B is heavier.** It achieves a true "one value" but: (1) it mutates a child's record on
every session start (the exact thing `recompute_mastery` is careful about — it defaults to a
dry run); (2) it forces `recompute_mastery` to model decay too, or the replay drifts; (3) it
changes the stored value's *meaning* from "BKT posterior" to "posterior, last decayed at
session start" — the W3.3 §5 caveat ("a BKT posterior, clamped by probes") gains a third
clause. **A gives the same visible behaviour with none of that.**

### Option C — do nothing on the model; document + defer (the null option)

Keep `forgets = 0`, keep the two clocks, and **only** (a) correct the `W3.3_bkt.md` G2/G3
wording so the three mechanisms are described accurately, and (b) note that the single-clock
unification is post-pilot, gated on the same data as G1 (a fitted `forgets`). This is the
right call **only if** Pradeep decides the band drift is not worth introducing before the
pilot, because the existing `FORGETTING_SUSPECT` probe already catches real forgetting
operationally (a stale, failed, probed skill gets demoted and re-practised).

## 5. The "one clock" fold — what actually has to change in the two mechanisms

Both A and B want the two external mechanisms to stop being *separate clocks* and instead
both read the **same decayed value / same elapsed time**:

- **Stale-mastery probe** (`STALE_MASTERY_DAYS = 14`): replace the hard 14-day boolean with
  "the skill's **decayed** mastery is below the threshold" (i.e. `decayed < 0.85`, or below a
  dedicated `P_FORGET_FLOOR`). Then `STALE_MASTERY_DAYS` and `T` are one concept: the number
  of days it takes to fall below the threshold. The `forgetting_suspect` classification keeps
  working; its window is now *derived* from `T` instead of a separate constant.
- **Spaced-review cadence** (`REVIEW_EVERY_N = 4` items): keep the *item-counted* injection
  (it is a good delivery policy and cheap), but **gate *which* node is injected and *whether*
  any is due on the same decayed value** — a node is review-eligible iff its decayed mastery
  has fallen below the threshold, and the most-decayed node is injected first. That makes
  "which skill to review and how soon" a function of elapsed time, not of how many items the
  child happened to complete this session — which is exactly the G3 complaint ("one long
  session and a return after a fortnight get the same schedule").

**The interaction risk (must be decided, §6 D5):** today `stale_mastered` is
`{mastered AND stale}` and review injection picks from it (`fringe.py:89`). Under decay, a
node that decays *below* `0.85` is **no longer "mastered"**, so it drops out of
`stale_mastered` and re-enters the **outer fringe** (`fringe.py:56`) instead. If we naively
kept the old `stale_mastered` gate, the review-injection path would quietly stop firing for
exactly the nodes we most want to review. The fix is to define review-eligibility from
**decayed mastery** (not from `is_mastered(stored)`), which is the fold in the paragraph
above. This is the single trickiest line in the whole design and the first thing an
implementation card must get right (it is where a regression test belongs).

## 6. The decision Pradeep has to make (open points)

1. **Read-time vs persisted (A vs B).** Recommended **A**: pure, no migration, §4 invariants
   untouched, no replay change. B only if a true single stored value is wanted and the
   replay+migration cost is accepted.
2. **Does the band drift down on its own?** Under A the parent/child *will* see a band drop
   between sessions with no child action. That is the "mastery silently dropping" the card
   flags. If that is undesirable, the mitigation is to **apply decay for *scheduling only*
   (review/probe) and keep the *display* band on the stored value** — i.e. split the read
   sites in §4's table into "scheduling reads (decayed)" and "display reads (stored)". That
   variant costs a flag at each read site but removes the visible drift entirely. **This is
   the single most consequential choice.**
3. **Floor.** `P_FORGET_FLOOR`. `P_L0 = 0.10` is the degenerate-zero guard but it lets a
   mastered skill decay to "Just beginning", which reads as *never learned*. A higher floor
   (e.g. `0.40` ≈ the "Getting there" boundary, or `0.60` ≈ `PROBE_DEMOTE_MASTERY`) means the
   child never sees a mastered skill collapse — the worst case is "I need a refresher", not
   "you don't know this at all". **Recommendation: `0.60`, tied to `PROBE_DEMOTE_MASTERY`**,
   so decay and probe-demote share one floor.
4. **Time constant `T` per class.** The main pedagogical lever. mc4 (chance-guessable) could
   forget faster than numeric (effortful). Suggested starting grid to tune, not a decision
   here: mc4 `T = 21`, numeric `T = 42`, floor `0.60` — under which a `0.92` numeric skill
   decays `0.92 → 0.85` in ~14 days (still "Got it" at two weeks, "Almost there" at a month).
5. **The §5 interaction risk.** Confirm review-eligibility is redefined from *decayed*
   mastery, and that a decayed-below-threshold node re-entering the **fringe** (re-locking
   dependants) is acceptable scheduling behaviour, or should be suppressed.
6. **Replay.** Under A, no change (replay = stored posterior). Under B, `recompute_mastery`
   must fold in the session-start decay.

## 7. Recommended shape for the next (implementation) card

If Pradeep signs **A + display-on-stored + floor 0.60 + per-class T**, the implementation
card is small and low-risk:

1. `engine/bkt.py`: `decay_mastery(...)`, `P_FORGET_FLOOR = 0.60`, per-class `T` map (one
   home), all pure + tested in a new pure-decay test file (does not exist yet).
2. `controller.py`: build the decayed *effective* view at `NODE_SELECT`; redefine
   `stale_mastered` + review trigger from decayed mastery (§5); point `_do_probe_classify`'s
   `stale` at the same clock; **leave `_do_bkt_update`'s stored write unchanged**.
3. `web/app.py`: keep display bands on the **stored** value (no visible drift) — or, if the
   visible-drift variant is chosen, `mastery_band(decayed)`.
4. A regression test in `tests/dialogue/` driving the §5 "decayed-below-0.85 node" case
   through the real FSM, and a `test_stale_mastery`-style test that the probe window is now
   derived from `T`.

Nothing here touches a protected path (`safety/escalation.py`, `eval/verify_numeric.py`, DB
transcript triggers, `.vendor/`) or `prompts/`, so no A18 safety-eval re-run is implied.

---

**Not decided here:** the actual `T`/`floor` values, read-time vs persisted, and the
display-drift question — all are Pradeep's. This card records the options, the worked
examples, the exact landing points, and the invariants so the decision is one conversation,
not another investigation.
