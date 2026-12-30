---
type: Mentar Design Doc
title: "Parent PIN gate — Phase-1 authentication for start / resume / ack"
status: "Built (2026-12-30) with the changes noted at the top; professional safety review still pending"
version: v0.1
generated:
  by: turnstone/claude-sonnet
  at: "2026-11-26"
sources: >
  docs/SAFETY.md Layer 3 §3.3 Step 6 (RESUMPTION GATE), §5.1 Phase 1 (Parent PIN gate),
  §5.2 Age Modes, §5.6 Parent Controls Summary; docs/design/W2.2_escalation.md §2–§4, §7
  (rollout guard); SECURITY.md ("No PIN gate on parent mediation"); src/mentar/web/app.py
  (_GROWN_UP_PREFIXES, set_lan_mode, /parent/ack, PARENT_ACK_CONFIRM_WORD);
  src/mentar/safety/escalation.py (protected, pure classifier); src/mentar/consent.py
  (local config-record precedent); src/mentar/paths.py (file-location authority)
tags: [safety, parent-pin, authentication, escalation, phase-1]
---

# Parent PIN gate — Phase-1 authentication for start / resume / ack

> **Built.** What follows is the original design, written before the code, so it speaks of the gate
> as not yet built.
>
> **Changed 2026-12-30 (maintainer).** A PIN for every lesson was too much friction. Freeze
> release, alert acknowledgement and grown-up settings always ask. Lesson start (default off),
> test start (on) and test pause or stop (on) are switches on the Parent PIN page. Where this
> document says a lesson start is always gated (§2.3, §2.5, §3), it describes the earlier design.

**Purpose.** This is the engineering contract for the **Phase-1 parent PIN gate**, the
mechanism SAFETY.md already specifies but the pilot does not yet build. It exists so an
implementer can close the single biggest gap between today and anything beyond
*"a parent is present for the whole session"* **without re-opening a safety judgment
call**: where the PIN lives, how it is verified, how a parent recovers it without
contacting anyone, what stops an online brute force, exactly which routes it gates, and
how it composes with `--lan` / `--expose-admin`.

> **Scope boundary.** This card is **REPORT ONLY** — no code. Nothing under `src/`
> changes on this branch. The file `safety/escalation.py` is a **protected path**
> (AGENTS.md RULES) and is **not** touched by this design; the PIN gate does not need to
> touch it (see §"What does not change"). What *does* change is the **authorization step
> of the RESUMPTION GATE** (SAFETY §3.3 Step 6) and the session-start control plane, and
> that is what needs safety review (§ Safety review). The two open W2.2 rollout guards
> (professional handoff-wording review + emergency-services signposting) are **not**
> closed by this gate and still gate *unsupervised* mode (§ Rollout guard).

---

## 1. The gap, as it stands in code

The pilot runs an **honour-system** parent-mediating mode: SAFETY.md §5.1 Phase 0 says
"there is no technical enforcement mechanism preventing a child from starting a session
without a parent," and SECURITY.md lists it openly as a known gap ("No PIN gate on parent
mediation … there is no authentication separating the child from parent controls").

Two code facts make the gap concrete on a **shared laptop** (the pilot's real deployment):

1. **The child *is* on loopback.** `src/mentar/web/app.py` keeps the grown-up surfaces
   (`_GROWN_UP_PREFIXES = ("/parent", "/settings", "/setup")`, `app.py:695`) off the LAN by
   allowing only loopback under `--lan` (`_keep_grown_up_pages_on_this_computer`,
   `app.py:749`). That is a real boundary against *other devices on the network* — but on
   one machine the child's keyboard and the parent's keyboard are both `127.0.0.1`. The
   allowlist cannot separate them.
2. **Lifting a freeze needs no secret.** `/parent/ack` (POST, `app.py:2188`) is the only
   path out of `ESCALATION_FREEZE`. It requires the parent to type
   `PARENT_ACK_CONFIRM_WORD = "RESUME"` (`app.py:2185`) — and that word is **printed on the
   page** (`templates/parent.html:21`). A printed word is a UX affordance ("you are about
   to resume"), not an authentication factor: anyone who can open `/parent` already has the
   answer. A child can therefore open `/parent` and type `RESUME` to clear a safety freeze
   that exists precisely so the *child cannot* clear it (`/restart` even goes to the length
   of refusing to restart out of a freeze, `app.py:2075`).

So today the only thing standing between a child and (a) starting a session alone, and
(b) resuming after an escalation, is that a parent is physically at the keyboard. The Phase-1
PIN gate replaces "parent physically present at the moment" with "parent *knows a secret the
child does not*," while keeping the transcript/escalation log fully intact.

### Threat model (unchanged from the pilot)

- **Adversary:** the learner, on the same machine, with the app open. Not a remote
  attacker.
- **Trust boundary:** the machine's keyboard / a local terminal. A child who can open a
  terminal on the parent's machine is already outside the "supervised pilot, parent present"
  trust boundary; the boundary the PIN defends is *the running app's UI*, which a child can
  and will reach on their own.
- **Asset:** the *actions* that a parent alone should perform — start a session, resume/ack
  an escalation, end a session, change grown-up settings. The *child's own* transcript is
  not the asset being protected (a child reading their own log is low-harm, and it is the
  parent's right to review it).

---

## 2. Design

### 2.1 PIN storage — salted `hashlib.scrypt`, local, never transmitted

The PIN is stored **only** as a salted `hashlib.scrypt` hash, locally, in the data dir,
gitignored, file mode `0600`. It is never written in plaintext, never logged, and never
transmitted (SAFETY §5.1: "stored as a salted hash locally; it is never transmitted").

- **Algorithm:** `hashlib.scrypt(pin_utf8, salt=salt, n=2**15, r=8, p=1, dklen=32)`.
  `scrypt` is memory-hard, which is what deters *offline* brute force in the case the record
  is ever exfiltrated; the *online* brute force (a child typing guesses at the running app)
  is handled by the rate limit in §2.4, not by the hash cost. `n=2**15, r=8, p=1` is
  ~1 GB of RAM and well under a second on any device in the pilot; these are tunables, not
  safety invariants.
- **Verification:** recompute the hash with the stored parameters and compare with
  `hmac.compare_digest` (constant-time). No timing oracle.
- **Location & format.** Follow the exact precedent of `src/mentar/consent.py`
  (`config/cloud_consent.yaml`, gitignored, located via `src/mentar/paths.py`). Add one
  record, located by `mentar.paths` so a packaged build and a source checkout agree:

  ```yaml
  # config/parent_pin.yaml  (gitignored, 0600, never committed)
  version: 1
  algorithm: scrypt
  n: 32768          # 2**15 — stored so verification is self-describing
  r: 8
  p: 1
  salt: <base64, 16 random bytes>
  hash: <base64, 32 bytes>
  set_at: <iso8601 UTC>
  ```

  `salt` is `secrets.token_bytes(16)`; `hash` is the 32-byte `scrypt` digest. Storing
  `n/r/p` in the record keeps verification forward-compatible if the parameters are ever
  tuned without a migration story. **Placeholders only — the committed design doc contains
  no real hash or salt.**
- **Why `scrypt` and not the existing `hashlib` uses:** the repo's other `hashlib` uses
  (`inference/chatgpt_login.py`, `grounding/cache.py`, `web/app.py:1772`) are
  `sha256` for identifiers / checksums — fast on purpose. A PIN is a low-entropy secret and
  must be slow, so it needs a KDF, and `scrypt` is the only memory-hard one in stdlib
  (the project constraint is **stdlib + turnstone.sdk only**, no `bcrypt`/`argon2` dep).
- **Record is additive and independent.** Creating/rotating the PIN record must **not**
  touch the DB transcript or the append-only `escalation_log` (protected invariants: DB
  transcript immutability, AGENTS.md RULES; escalation log "immutable — it cannot be
  deleted from the parent log", SAFETY §3.3 Step 2). A PIN reset never deletes session data.

### 2.2 Setting, changing, and resetting the PIN

Three operations, three surfaces. All write through `mentar.paths` and bump `set_at`.

1. **Set (first time) — during parent setup.** SAFETY §5.1: "PIN is set during parent
   setup." The `/setup` flow (already a grown-up, loopback-only surface) gains a PIN step:
   parent types the PIN and confirms it. It is written once, `0600`, and setup records that
   a PIN is now active.
2. **Change (PIN known) — parent surface.** `/settings` (or a sub-route) lets the parent
   change the PIN by proving the current one, then entering the new one. This is the
   day-to-day path and needs no support.
3. **Reset (PIN forgotten) — needs *no support* and no network.** This is the load-bearing
   requirement. The recovery path must be one **only a parent physically at the machine can
   do, and a child alone cannot**, with **no project, no phone call, no internet**:

   - **A `mentar` CLI command, run in a terminal on the machine** — e.g.
     `mentar reset-parent-pin` (with `set-parent-pin` / `change-parent-pin` as the known
     variants). It prompts the parent to type the new PIN twice in a terminal, then writes
     the record.
   - **Why a terminal is an acceptable trust boundary:** the pilot's whole trust boundary is
     *the machine's keyboard belongs to the parent*. A child who can open a terminal on the
     parent's machine has already crossed the "parent present" line the pilot relies on;
     the terminal is strictly *more* parent-only than the browser UI. This is consistent
     with the existing threat model and with the repo's CLI conventions (`mentar setup`,
     `mentar backup`, `mentar serve`). It is also **strictly better than today**, where there
     is no authentication at all.
   - **The reset clears *only* the PIN record.** It must not wipe transcripts or the
     escalation log (see §2.1). The parent gets their PIN back without losing the child's
     data or the immutable safety log.
   - **A network reset is explicitly *not* part of this design.** There is no emailed
     token, no "forgot PIN" web flow, and no support queue — that would be a new remote
     attack surface on a children's product. If a parent is off-device, the recovery is:
     come back to the machine, open a terminal, run the command.

### 2.3 Default on/off by age mode

Per SAFETY §5.6, "Session PIN gate (Phase 1): On / Off — **On (under-13), Off (13+)**," and
§5.2: parents may keep a 13+ child in parent-mediated mode (PIN on) but may not place an
under-13 child in independent mode (PIN off). So the gate's **default** is a function of
`age_mode`, stored per learner (`store.create_learner(age_mode="parent_mediated")`,
`store.assert_parent_mediated`). The pilot is `parent_mediated`-only today
(A19, `assert_parent_mediated`, `__main__.py:96`), so in practice **every pilot learner
defaults to PIN on**. For 13+ independent mode (not yet buildable under the pilot's A19
scope), the default is **off**, with the parent able to enable it. The gate can be toggled
per-learner in `/settings` within those bounds: under-13 can be on or off *only if the
parent chooses off is disallowed for under-13* — per §5.2 the parent may lower, not raise,
the independence threshold, so an under-13 learner's PIN default stays on and the *hard
floor* is that an under-13 session is never reachable without the PIN. (Encoding detail for
the implementer: gate required = `(age_mode == "parent_mediated") OR
(pin_enabled_override)`, where `pin_enabled_override` is the parent's explicit "keep a 13+
child mediated" choice.)

### 2.4 Rate limit — stop the online brute force

`scrypt` covers the offline case; the rate limit covers the child typing guesses at the
running app. Design:

- **Key on the source address.** On loopback (the shared-laptop case) every guess comes
  from `127.0.0.1`, so per-address limiting is per-device — exactly the case to catch.
  Under `--expose-admin` a *network* client guesses too, so per-address limiting covers it
  as well (the limit must not be scoped to loopback only).
- **Window:** fixed/sliding window of **N failed verifications (default 5) in W (default
  15 min)**. On breach, **lock that address for C (default 30 min)**; further attempts
  during the lock return the same "locked" response with no state change.
- **Persist the counter to disk** (a sidecar of the PIN record, same data dir). A child
  must not be able to reset the counter by restarting the server — the counter survives
  restarts.
- **No oracle on the lock.** After the lock, the response is identical whether the guess
  was right or wrong and whether the address is locked; the only extra information is a
  "try again in X minutes," which a parent (not the child) is the intended audience for.
- **Recovery is never blocked by the limit:** the §2.2 CLI reset is *not* rate-limited (it
  is terminal-authenticated, a different boundary), so a locked-out *parent* is never
  stuck — they run the reset command. The limit only ever holds the *child's UI* back.
- **Stdlib only:** time-based counting, no new dependency.

### 2.5 Exactly which routes are gated

The gate is on the **parent control plane — the actions that start, end, or un-freeze a
session, and the grown-up config mutations** — not on the child's lesson or the parent's
read-only review. "Gated" means: the route checks the learner's `age_mode`/override; if the
gate is required, a correct PIN (with §2.4 rate limiting) is required **before the action
takes effect**. A failed/missing PIN is a no-op that changes no state (same posture as the
current wrong-`RESUME` no-op, `app.py:2193`).

| Route | Method | Gated? | Reason |
|---|---|---|---|
| `/choose` | POST | **Yes** | Session *start* — sets the subject and drops into `/learn` + first turn. SAFETY §5.1: "A child cannot begin a tutoring session without the parent entering the PIN." |
| `/topics` one-tap start | (start action) | **Yes** | A pinned-session *start* (topic_jump_and_practice.md) — same "begin a session" boundary as `/choose`. |
| `/parent/ack` | POST | **Yes** | The **resume/end out of `ESCALATION_FREEZE`** — SAFETY §3.3 Step 6 RESUMPTION GATE. This is the card's headline gap: today only the printed word `RESUME` guards it. The PIN *replaces the printed word as the secret*; `RESUME` remains the action-confirm (see §"What does not change"). |
| `/restart` | POST | **Yes** | *Starts a new session* after one ended ("Start again"). It already refuses to clear a freeze (`app.py:2075`); with the gate it also requires the PIN to start the next session. |
| `/settings/curricula/…` | POST | **Yes** | Grown-up *config mutation* (turn curricula on/off). On a shared laptop a child is on loopback, so these must be parent-gated, not just LAN-gated. |
| `/settings/curriculum-packs/…/install|uninstall` | POST | **Yes** | Grown-up *config mutation* (install/remove packs). |
| `/setup` | POST | **Yes** | Repoints the backend / completes setup — grown-up action. (Also where the PIN is first set, §2.2.) |
| `/setup/chatgpt-login` | POST | **Yes** | Grown-up action (cloud backend login). |
| `/learn`, `/answer`, `/topics` (GET), `/progress`, `/done`, `/frozen` | — | **No** | The child's own lesson surface. Gating these would defeat the product; the PIN is not a child-auth, it is a *parent-action* auth. |
| `/parent` | GET | **No (default)** | Read-only parent *log review* (transcript + escalation log). The asset is the *actions*, not the read. A child reading their own log is low-harm and it is the parent's right to review friction-free. **Exposed as a stricter option** (`pin_read_review`) if a deployment wants to PIN-gate the read too — off by default. |
| `/settings`, `/setup` (GET) | GET | **No** | Read-only config *views*; the mutations are what is gated. |

> **Note on `/parent/ack` and the confirm word.** The current `PARENT_ACK_CONFIRM_WORD =
> "RESUME"` is kept as the **action confirmation** (resume *vs* end) but is **no longer the
> secret**: the PIN is entered first (and rate-limited), *then* the page asks the parent to
> confirm `resume`/`end`. A child who can see `RESUME` on the page can no longer act on it
> because they cannot produce the PIN that unlocks the form.

### 2.6 Interaction with `--lan` / `--expose-admin`

The LAN allowlist and the PIN gate are **orthogonal and additive** — they defend two
different boundaries, and the PIN gate *fills the hole the allowlist cannot*:

- **`--lan` (default, grown-up pages loopback-only):** the allowlist keeps `/parent`,
  `/settings`, `/setup` off the network; the child tablet reaches only the child surface.
  The **PIN gate adds protection against the child *on the same machine*** (loopback),
  which the allowlist does nothing about. Both are on at once.
- **`--expose-admin` (grown-up pages also on the network):** the allowlist *lifts* the
  loopback restriction, so `/parent`, `/settings`, `/setup` and their POSTs are reachable
  by any device on the LAN. At that point **there is no other boundary** between a network
  client (or the child) and the parent control plane — so the PIN gate is not just helpful,
  it is **the** protection. Design rule: **when `--expose-admin` is on, the PIN gate is
  mandatory and cannot be skipped** for the gated routes. The existing startup banner
  (`__main__.py:843`, which already warns "the PARENT VIEW, SETTINGS and SETUP are on the
  network too") is extended to say the network client **must have the PIN**. A
  `--expose-admin` server with no PIN record set is a misconfiguration the startup should
  **refuse to start** (or loudly require) rather than silently expose grown-up actions
  over the network with zero auth.
- **Rate-limit scoping** (§2.4) keys on the source address in both modes, so a LAN client
  under `--expose-admin` is limited per-IP, not just the loopback child.
- **The PIN is never sent over the LAN in a form an observer could reuse to bypass it** —
  it is verified server-side against the stored hash; over `--expose-admin` the transport
  concern (http, not https) is a *separate, pre-existing* property of `serve` and is out of
  scope here, but the design notes it: the PIN is a local-first secret and the pilot's
  rollout guard (no unsupervised mode) is what keeps `--expose-admin` an explicit, loud,
  opt-in choice.

### 2.7 What does not change

- **`safety/escalation.py` is untouched.** It is a *pure classifier* (its module docstring
  says the caller does "logging, freeze, and handoff"; the RESUMPTION GATE is "FSM
  responsibilities, not this module"). The PIN gate changes the **authorization** of the
  resume/ack and the session start — that lives in `web/app.py` + `SessionController
  .parent_acknowledge` (`controller.py:685`) — **not** in the protected classifier. No
  change to `escalation.py` is required to build this.
- **Transcript + escalation-log immutability** (DB triggers; SAFETY §3.3 Step 2) are
  untouched. A PIN set/change/reset never deletes or alters session or escalation data.
- **The two W2.2 rollout guards are not closed.** Professional handoff-wording review and
  emergency-services signposting (W2.2 §7 / SAFETY §3.5) still gate *unsupervised* mode.
  The PIN gate is a Phase-1 *authentication* mechanism; it does not make handoff wording
  safe and it does not add crisis signposting. It must be presented as such, not as
  "pilot now safe unsupervised."
- **`RESUME` remains** as the action-confirm (resume vs end) — it is a UX affordance, and
  removing it would change the parent UX for no security gain now that the PIN is the
  secret.

---

## 3. Test plan

Design-level; to be executed by the implementing card, not this one. All web tests build
their client via `tests/web/test_client_helper.py:make_test_client()`, which injects this
server's own `Origin` header — **required**, because every mutating route is origin-checked
(Turnstone 393) and a PIN `POST` that omits it gets a 403 before the PIN logic runs. Tests
reload `mentar.web.app` and pass the reloaded module to `make_test_client(app_mod=...)`,
and stub `app_mod._llm_call_cached`.

1. **PIN round-trip.** Set a PIN via the setup path → the PIN record (§2.1: the
   gitignored config file in the data dir) exists, `0600`, `version:1`, `algorithm: scrypt`,
   with **no plaintext PIN anywhere** in the file (assert the raw PIN bytes are not a
   substring of the file). Verify the correct PIN passes, a wrong PIN is rejected, and
   verification is constant-time (uses `hmac.compare_digest` — assert on the code path,
   not timing).
2. **Route gating table (§2.5), one test per row.**
   - Gated + gate-required (under-13 default): `/choose` POST, `/parent/ack` POST,
     `/restart` POST, `/settings/curricula/…` POST, `/setup` POST, `/setup/chatgpt-login`
     POST, `/topics` start — each **without** a PIN is a no-op that changes **no** state
     (no new controller, no `ESCALATION_FREEZE` cleared, no curriculum toggle), and **with**
     the correct PIN proceeds.
   - Child surface **not** gated: `/learn`, `/answer`, `/topics` GET, `/progress` render and
     work with no PIN.
   - `/parent` GET not gated by default; with the `pin_read_review` option, gated.
3. **Resume-out-of-freeze (the headline case).** Drive a session into
   `ESCALATION_FREEZE` (reuse the escalation fixture path). Assert `/parent/ack` with the
   printed word `RESUME` **but no PIN** does **not** clear the freeze (this is the regression
   the card names). Assert `/parent/ack` with **PIN + `RESUME`** clears it and the FSM
   resumes to the next question.
4. **Rate limit.** 5 wrong PINs on the gated route within the window → the 6th (even with
   the right PIN, while locked) is rejected and returns the locked response; the counter is
   **persisted** (restart the app in-test and the lock survives); the §2.2 CLI reset is not
   affected by the lock.
5. **Reset needs no support.** `mentar reset-parent-pin` (CLI, stubbed terminal input)
   writes a new valid record, the new PIN verifies, the old PIN no longer verifies, and the
   DB transcript / `escalation_log` row counts are **unchanged** (immutability preserved).
6. **`--expose-admin` composition.** With `set_lan_mode(True, expose_admin=True)`: a
   *non-loopback* source address can reach the grown-up routes (allowlist lifted) but the
   gated actions still require the PIN; a `--expose-admin` start with **no** PIN record
   set is refused (or loudly required) at startup. With `expose_admin=False`, the grown-up
   routes are loopback-only *and* PIN-gated on loopback.
7. **Default by age mode.** under-13 / `parent_mediated` learner → gate required with no
   config; 13+ independent learner → gate off by default, on when the parent enables the
   override.
8. **OKF conformance (this card's own gate).** `docs/design/PARENT_PIN_GATE.md` is a
   concept document: it opens with frontmatter whose **first field is `type:`** and carries
   a `generated: {by, at}` block with a truthful `by` actor — so
   `tests/test_okf_conformance.py` stays green.

**This card's runnable checks (REPORT ONLY):** `tests/test_okf_conformance.py` and
`ruff check .` only — **not** the full suite (the full gate is run by Claude Code before
any PR).

---

## 4. Safety review (what needs sign-off)

Per the card, this design **touches the escalation path**, and `safety/escalation.py` is a
protected path (AGENTS.md RULES: "escalation/freeze + the fixed handoff wording. Changes
need safety review."). The items below need a **safety review** before implementation; the
rest (scrypt parameters, rate-limit constants, file location, YAML shape) are
engineering-only tunables.

1. **The RESUMPTION GATE authorization change (SAFETY §3.3 Step 6).** Today Step 6 Phase 0
   is "acknowledgment = parent physically present and pressing a clearly-labelled
   'Acknowledged — resume' button"; Phase 1 is "the same acknowledgment, gated behind the
   parent PIN." Replacing the printed `RESUME` word with a verified PIN as the thing that
   unlocks `/parent/ack` **is** a change to how a session leaves a safety freeze. Even though
   no *code* in `escalation.py` changes, the *spec's* resume-authorization does, and that is
   the safety-sensitive part. **Needs safety review.**
2. **The "no-support reset" path (§2.2.3).** A PIN reset on a children's product is a
   *bypass of the authentication*, so the trust-boundary argument ("a terminal on the
   machine = parent-only, consistent with the pilot's keyboard-is-the-boundary model;
   strictly better than no auth today") needs sign-off. Confirm the reset cannot be driven
   by the child alone and cannot wipe the immutable transcript/escalation log. **Needs
   safety review.**
3. **Lockout behaviour (§2.4).** A lock can delay a *parent* from resuming. Confirm the
   recovery story (CLI reset is never locked) is acceptable and that a locked child is left
   in a safe, non-degraded state (they see the frozen handoff message; nothing worse).
   **Needs safety review.**
4. **`--expose-admin` ⇒ PIN-mandatory (§2.6).** Confirm the rule "expose-admin with no PIN
   set is a refused start" is the right posture for a children's product, versus a loud
   warning. **Needs safety review.**
5. **Default-on floor for under-13 (§2.3).** Confirm the "under-13 session is never
   reachable without the PIN; the parent may not raise the independence threshold" floor
   matches §5.2. **Needs safety review.**

**Not** safety review (engineering): `n/r/p` values, window/lockout constants, the exact
data-dir file name, YAML record shape, whether `pin_read_review` is on or off by default
(subject to item 1's review of the read surface if turned on).

---

## 5. Open questions (left open for Claude Code / the implementing card)

1. **`pin_read_review` default.** Recommend **off** (read-only review stays friction-free);
   needs item 1's review to confirm.
2. **Does the gate also cover `run-session` (the headless CLI path, `__main__.py`)?** The
   pilot's web app is the child-facing surface; `mentar run-session` is a headless/eval
   path with no PIN UI. Recommend **out of scope** (no interactive child to gate), but flag
   it so the implementer doesn't silently assume only the web app matters.
3. **Exact rate-limit constants.** 5 / 15 min / 30 min are starting values; the
   implementing card should confirm they are not so lax as to allow a determined child to
   brute a 4-digit PIN in a sitting (4 digits = 10 000 guesses; 5 per 15 min is ~1 day,
   comfortably safe) nor so tight as to lock a parent out for an unreasonable time.
4. **Where the gate-required check lives.** Recommend a single helper in
   `web/app.py` (next to `set_lan_mode`) so every gated route calls one function — but that
   is an implementation detail, not a safety decision.

---

## 6. Non-goals

- Not a general auth system, not SSO, not per-user accounts, not a remote/online PIN
  recovery, not HTTPS/TLS (a pre-existing property of `serve`), not a change to the LLM or
  curriculum pipeline, not the W2.2 rollout guards (handoff wording, crisis signposting),
  not the 13+ independent *mode* itself (only the PIN default for a 13+ learner who is kept
  in parent-mediated mode).
