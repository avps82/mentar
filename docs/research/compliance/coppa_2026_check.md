---
type: Mentar Compliance Research
title: "COPPA Post-April-2026 Compliance Check (DRAFT)"
description: DRAFT tabulation of Mentar's documented data posture against the amended COPPA rule (16 CFR 312, full compliance 22 April 2026). Prepared from the repository only. Not legal advice.
tags: [compliance, legal, coppa, us, draft]
generated: { by: "turnstone (automated worker, card 401)", at: "2026-11-26T17:25:00Z" }
sources: "SECURITY.md; docs/SAFETY.md §4.1–4.7, §5.1–5.6; docs/PILOT_CONSENT.md; docs/LICENSE_AUDIT.md; docs/research/compliance/coppa.md; docs/research/compliance/overview.md; docs/PHASE0_STATUS.md (W5.4); docs/REMAINDER_PLAN.md §C; FTC press release 2025-01-16 (ftc.gov); Latham & Watkins summary of the final rule 2025-05-14 (lw.com)"
---

# COPPA Post-April-2026 Compliance Check (DRAFT)

> **DRAFT prepared by an automated worker from the repository only -- not legal advice; the amended COPPA rule text must be checked by the maintainer before anything relies on it.**

**Jurisdiction:** United States
**Rule:** COPPA Rule, 16 CFR Part 312, as amended by the FTC final rule of 22 April 2025 (full compliance 22 April 2026)
**Source task:** W5.4 (PHASE0_STATUS.md, G2 blocker) and REMAINDER_PLAN §C — the formal compliance-language pass (COPPA 2025 / GDPR-K) against the public docs had not been done.
**Prepared:** 2026-11-26, from the repository at the base of branch `ts/401-coppa-check` (main @ 9162af9).

This document is input for the maintainer's W5.4 / G2 verification. It is a tabulation of what the
repository's own documents say, checked against the amended rule as reported by two secondary
sources. It does **not** assert that Mentar complies or does not comply with anything.

The existing mapping in [`coppa.md`](coppa.md) (2026-07-23) already lists the 2025 amendments in
outline. This draft adds three things: (1) the post-publication verification pass against the
amended rule's specific provisions, (2) the data-posture tabulation with per-row citations, and
(3) the gap list in §5.

---

## 1. The amended rule — what the secondary sources say (verify against the original)

Web access was available at preparation time. The Federal Register original
(document 2025-05904) was **not accessible** (access-verification page), so every item below is
from two secondary sources and is listed in §6 as must-verify. Nothing below is quoted from the
rule text itself.

| Requirement | What the secondary sources report | Secondary source |
|---|---|---|
| Effective / compliance dates | Published in the Federal Register 2025-04-22; effective 2025-06-23 (60 days after publication); full compliance 2026-04-22 (one year), with earlier compliance dates for some FTC-approved safe-harbor program amendments | FTC press release 2025-01-16; Latham & Watkins 2025-05-14 |
| Separate consent for third-party disclosure | New 16 CFR § 312.5(a)(2): separate verifiable parental consent before disclosing children's personal information to third parties. The FTC stated disclosures for **receiving monetary compensation, advertising, or developing/training AI** are never "integral" to the service, so separate consent applies to them. The FTC did not prescribe how or when the separate consent must be sought (may be in the initial consent flow or later) | FTC press release; Latham |
| Data retention | 16 CFR § 312.10: retain only "for as long as is reasonably necessary to fulfill the specific purposes for which it was collected"; **operators may not retain the information indefinitely**; a **written data retention policy** is required and must appear in the online notice (16 CFR § 312.4). The proposed "for any secondary purpose" language was **omitted** from the final rule | Latham; FTC press release (confirms the indefinite-retention prohibition) |
| Expanded definition of "personal information" | Non-exhaustive list of **biometric identifiers** added (fingerprints, voiceprints, handprints, retina patterns, iris patterns, genetic data — Fed. Reg. at 16928); **government-issued identifiers** also reported as added (FTC press release only). **Persistent identifiers were NOT added to the definition** — they matter only to the pre-existing "support for internal operations" exception, which gains new notice requirements (16 CFR § 312.5(c)(7)) | Latham; FTC press release |
| Written security program | Operators must "establish, implement, and maintain a written children's personal information security program" with safeguards appropriate to the sensitivity of the data and the operator's size and complexity (Fed. Reg. at 16960). No separate program needed if the operator's existing security program already covers children's data. (No CFR section number given in the secondary source — verify.) | Latham |
| "Mixed audience website or online service" | New stand-alone definition at 16 CFR § 312.2; a subset of child-directed services, not an expansion; such services may rely on the § 312.5(c) exceptions before collecting age information | Latham |
| **Not adopted** | Push-notification / engagement limits; a school-authorization (education technology) consent exception (declined, FERPA conflict); an audience-composition exemption | Latham |

---

## 2. Mentar's data posture, as documented in the repository

Every row below is **as documented** — it restates what the cited file says, not what the code
was observed to do.

| What | Where (as documented) | Retention (as documented) | Source (as documented) |
|---|---|---|---|
| Learner profile (year-level, age-mode, curriculum template) | Local SQLite on the parent-controlled device | Until parent deletes | SAFETY.md §4.3; PILOT_CONSENT.md §2 |
| Per-turn transcripts (child input + system response), **append-only** — DB triggers reject UPDATE/DELETE | Local SQLite | Pilot retains everything; no automatic purge exists; **deletion = delete the `.db` file** (ratified 2026-07-04, option ii) | SAFETY.md §4.3, §4.6; SECURITY.md "Data & privacy posture" |
| BKT mastery state (per skill, per session) | Local SQLite | Until parent resets or deletes | SAFETY.md §4.3 |
| Help events (timestamp, concept, modality, re-check outcome) | Local SQLite | Pilot retains everything (the "rolling 90 days (suggested)" cell in the §4.3 table describes a mechanism that was **never built** — see §5 item 8) | SAFETY.md §4.3, §4.6 |
| Probe events (timestamp, concept, outcome class) | Local SQLite | Pilot retains everything (same caveat as Help events) | SAFETY.md §4.3, §4.6 |
| Escalation log (trigger text verbatim, timestamp, category), **immutable** | Local SQLite | Until parent explicitly purges; purge requires confirmation | SAFETY.md §4.3 |
| Parent's cloud LLM API key (if a cloud backend is opted in) | Parent's own device, gitignored `config/.env`; sent only to the chosen provider | Parent-controlled | SAFETY.md §4.5 |
| Grounding content (Kiwix ZIM files) | User-supplied, served from local storage, **not fetched at runtime**; some sources are non-commercial (Khan CC BY-NC-SA — not for commercial/hosted use) | Operator-managed files | SAFETY.md §4.1; SECURITY.md "Content licensing note"; LICENSE_AUDIT.md |

**Never collected (OSS local edition, as documented):** voice/audio, video/camera, biometric
identifiers of any kind, device identifiers (IMEI, MAC, advertising IDs), location data, any data
from sources other than the child's typed session inputs, and any data about the child's
activities outside Mentar (SAFETY.md §4.3).

**No telemetry / analytics / usage data** is transmitted to any Mentar server, CDN, or third
party in the default local configuration; no cloud API is called unless the parent explicitly
opts in (SAFETY.md §4.1, §4.7).

The repository's own regulatory framing for the local edition: "no operator collects child
data" under the OSS local edition, so the heaviest COPPA/GDPR-K obligations are said to attach
to the parent as household operator, where household-activity exemptions typically apply — and
the document itself marks this **[⚠️ Regulatory status — verify before any non-local
deployment]** (SAFETY.md §4.1).

---

## 3. Parental-consent flow, as documented

1. **Signed consent before any child session.** A completed, signed `PILOT_CONSENT.md` must be
   on file **before the first session with a real child** — a precondition of the pilot, not
   paperwork after the fact (W2.5 gate). The note is printed and retained locally, never
   transmitted (PILOT_CONSENT.md, Gate + §6).
2. **Parent setup flow with no implicit consent.** No child data is processed before the
   parent completes setup (acknowledgment of data handling, learner-profile configuration,
   summary of what is stored and how to review it); the first session cannot begin until it is
   complete (SAFETY.md §4.2).
3. **Under-13 = parent-mediated mode.** A parent/guardian is physically present for the entire
   session and is the supervising adult. Pilot enforcement is the **honor system** (parent
   present + full transcript logging + parent review); the **PIN gate is Phase 1**, not built
   for the pilot (SAFETY.md §5.1–5.2; SECURITY.md; PILOT_CONSENT.md §3).
4. **13+ = independent with oversight.** Transcripts and logs remain reviewable by the parent at
   all times; the parent may keep a 13+ child in parent-mediated mode, but may not move an
   under-13 child into independent mode (SAFETY.md §5.2).
5. **Child-facing transparency.** At session start the child is told Mentar is a computer
   learning helper; privacy information is available in age-appropriate language
   (SAFETY.md §5.5).
6. **Parent rights.** The parent may stop the session at any time, review or delete any stored
   data at any time, and participation is voluntary (PILOT_CONSENT.md §5). The only documented
   deletion mechanism is deleting the whole `.db` file (SAFETY.md §4.6).

---

## 4. Optional cloud backend — what leaves the device, as documented

- **Off by default.** Opt-in is gated on an explicit acknowledgment: checkbox + typed `AGREE`
  in `/setup`, or `mentar setup --runtime openai|claude` with `--accept-cloud-terms` / typed
  `AGREE`; consent is recorded per-backend in `config/cloud_consent.yaml` and **enforced at the
  LLM chokepoint** (SAFETY.md §5.6, §4.5).
- **What leaves:** session-turn content (child inputs + generated responses) is transmitted to
  the chosen third-party API **under the parent's own account**. The parent's API key is stored
  locally and sent only to that provider (SAFETY.md §4.5). Cloud connections use TLS, enforced
  at the HTTP client layer (SAFETY.md §4.7).
- **Operator attribution (the repository's stated position):** the parent, not Mentar, becomes
  the operator/controller for that data flow, and the parent is responsible for reviewing the
  provider's terms before opting in — flagged **[⚠️ Verify operator-attribution treatment
  before any launch framing — SPEC §20.1]** (SAFETY.md §4.5).
- The local-only statements in the consent note stop applying once a cloud backend is opted in;
  the note says so (PILOT_CONSENT.md §2).

---

## 5. Gaps against a typical COPPA checklist — limited to what the repository itself shows

These are observations about the documents, not legal conclusions. "Gap" means: a checklist
item where the repository's own documents show an open, flagged, or undocumented position.

1. **Operator status / child-directedness determination.** The repository's position is that the
   OSS local edition is not an operator collecting child data (coppa.md; SAFETY.md §4.1), but
   the document flags this as unverified (§4.1 ⚠️), and the amended rule's new
   "mixed audience website or online service" definition (§ 312.2) is **not applied anywhere in
   the repository's documents**. Whether any deployment mode (including the opt-in cloud
   backend) makes Mentar or the parent an "operator" is a legal determination the repo leaves
   open (SAFETY.md §4.5 ⚠️).
2. **Public docs do not cite the amended rule.** SECURITY.md, SAFETY.md and PILOT_CONSENT.md do
   not reference the post-April-2026 rule text; only `docs/research/compliance/coppa.md`
   (2026-07-23) maps the "2025 amendments", in outline. The formal compliance-language pass
   against the public docs is exactly the work this draft was written to feed
   (REMAINDER_PLAN.md §C).
3. **Retention policy vs. the amended rule.** The ratified pilot policy is "retain everything;
   deletion = delete the `.db` file" with no time-boxed purge mechanism (deferred to Phase 1 —
   SAFETY.md §4.6). Nothing in the repository applies the amended rule's "reasonably necessary /
   not indefinitely" language (§ 312.10) to that policy. Whether the pilot's posture satisfies
   it, or the pilot is in scope at all, is a determination this draft does not make.
4. **Deletion granularity.** The parent-facing promise is "delete any stored data at any time"
   (PILOT_CONSENT.md §5); the only documented mechanism is whole-file deletion of the `.db`
   (SAFETY.md §4.6) — no partial/row-level deletion exists.
5. **Cloud consent gate vs. "separate consent".** The repository documents an explicit
   acknowledgment (checkbox + typed AGREE, enforced at the LLM chokepoint) for the cloud
   backend, but nowhere maps it to the amended rule's separate-consent requirement
   (§ 312.5(a)(2)); and the operator-attribution position it rests on is flagged for
   verification (SAFETY.md §4.5 ⚠️).
6. **Written security program.** SAFETY.md §4.7 states Mentar "maintains a written
   information-security program per COPPA 2025 requirements" and lists at-rest / in-transit /
   access-control / breach-response measures for the local edition, but the repository shows no
   single consolidated security-program document, and §4.7 itself says the hosted tier "will
   require a full formal written security program before any data is processed" — i.e. not yet
   in place.
7. **Pilot safety gaps the repository lists itself** (SECURITY.md): no PIN gate (honor-based
   parent mediation), no emergency-services signposting, handoff wording not professionally
   reviewed; the rollout guard forbids moving beyond the supervised single-family pilot until
   those close. These are child-safety items rather than COPPA items per se, but they bear on
   the supervised-consent posture this draft tabulates.
8. **Internal documentation inconsistency.** SAFETY.md §4.3's data table still carries
   "rolling 90 days (suggested)" / "Parent-configurable" retention cells for transcripts, Help
   and probe events, while the ratified §4.6 (2026-07-05) says no purge mechanism exists or is
   planned for the pilot and SECURITY.md says "the pilot retains all data". A compliance-language
   pass should reconcile the two places.

---

## 6. Maintainer must verify

**Rule-side — every claim in §1 was taken from secondary sources (FTC press release
2025-01-16; Latham & Watkins summary 2025-05-14). The Federal Register original (2025-05904)
was not accessible at preparation time and is authoritative:**

- All §1 items against the rule text (16 CFR Part 312 as amended, Fed. Reg. 2025-05904).
- The CFR section number for the written-security-program requirement (secondary source gives
  only Fed. Reg. at 16960).
- Whether "government-issued identifiers" is in the final definition (FTC press release says
  yes; the law-firm summary lists only the biometric additions).
- The exact "never integral" list in § 312.5(a)(2) (monetary compensation / advertising /
  AI development-and-training).
- The exact final § 312.10 retention language and whether any deletion-procedure standard
  accompanies it.

**Repository-side — items the repository's own documents already flag:**

- SAFETY.md §4.1 ⚠️: "Regulatory status — verify before any non-local deployment."
- SAFETY.md §4.5 ⚠️: "Verify operator-attribution treatment before any launch framing — SPEC
  §20.1."
- SAFETY.md §4.6: the time-boxed purge mechanism is deferred to Phase 1 and "requires its own
  design + ratification before being promised in this document again."
- SECURITY.md rollout guard: no independent/unsupervised mode until the W2.2 guards close.
- W5.4 (PHASE0_STATUS.md) is a **G2 blocker** ("verify") — closing it is the maintainer's call
  once this draft has been verified.

---

*Not legal advice. This DRAFT was generated from the repository documents only, at main @
9162af9 (branch `ts/401-coppa-check`, card 401). It is input for the maintainer's W5.4 / G2
verification, not a compliance opinion, and must be checked by the maintainer before anything
relies on it.*
