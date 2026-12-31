---
type: Mentar Guide
title: Releasing Mentar — feature-driven, one public push
description: How a public Mentar release is defined, cut and published — by its feature cards, with fixes riding along, as one atomic push of main plus a tag.
tags: [guide, release, process, github]
generated:
  by: claude/sonnet-5.5
  at: "2026-11-25T12:45:00Z"
---

# Releasing Mentar

Mentar is public on GitHub (`avps82/mentar`) with tagged releases. Forgejo is the private
staging repo: cards merge there freely, and **nothing reaches GitHub except through
`scripts/release.sh --publish`** — one atomic push of `main` plus one release tag.
There is deliberately no automatic Forgejo → GitHub mirror.

## The model

- **A release is driven by a feature.** The board cards that *define* a release carry
  `release: <version>` on their line of the board (a feature's design card and its build
  card). The release is ready when every one of them is merged.
- **Fixes and chores ride along.** Every other card merged into Forgejo `main` since the last
  tag ships in the next release. They carry no `release:` key and are never warned about.
- **One public push per release** — never a push per card.
- **The one exception: a security patch.** A release whose defining cards are all fixes is
  allowed only with `--security-patch`, and bumps PATCH, not MINOR.
- Because `main` is one line of history, a card marked for a **later** release must not merge
  before this one is cut — `scripts/release.sh` refuses, since it would ship early and half-done.

## Version numbers

The tag is `vX.Y.Z-preview` (continuing `v0.1.0-preview`, `v0.1.1-preview`). A feature release
bumps MINOR, a security patch bumps PATCH. `pyproject.toml` and `src/mentar/__init__.py` carry
the same number **without** the `v` and the `-preview` suffix: `v0.1.2-preview` ↔ `0.1.2`.
Bump them in a normal PR merged before the release.

## The flow

1. Cards merge into Forgejo `main` through PRs, using **"Create merge commit"**. `scripts/release.sh`
   finds a card by the merge subject (`… from ts/NNN-slug into main`); a squash or rebase
   merge leaves no card trace, so the card would count as "not merged". A pull request from
   another branch counts if its title names the card, as `(card 412)` or `(cards 412/612)`, written exactly so. Use it only on the pull request that finishes the card.
2. Features are marked `release: vX.Y.Z-preview` on the board. When the last defining card
   merges, the mirror (card 411) sends one Discord DM: "ready to release".
3. Bump the version in a PR (see above).
4. Dry run: `scripts/release.sh vX.Y.Z-preview --board <path to the board file>`.
   It checks the preconditions, prints the release notes, runs the full gate, and pushes nothing.
5. Publish (you, with your own credentials — never a worker or an agent):
   `scripts/release.sh vX.Y.Z-preview --board … --publish`.
6. Create the GitHub release, then start the binary builds on the tag straight away:
   `gh release create vX.Y.Z-preview --repo avps82/mentar --title vX.Y.Z-preview --notes-file dist/release-page-vX.Y.Z-preview.md`
   `gh workflow run build-binary.yml --repo avps82/mentar --ref vX.Y.Z-preview`.
   Check that three files appear on the release. The README's download link points at the
   latest release, so make it a normal release, not a pre-release.

The release page and the tag message come from the plain-words file in `docs/releases/` named
after the version (written before the release; its front matter is dropped). Without that file the
card list the dry run writes to `dist/` is used.

## What `scripts/release.sh` refuses

On `main` only; clean tree; local `main` equal to `origin/main`; a malformed version; a tag
that already exists on either remote; a `pyproject.toml` version that does not match; a public
`main` that is not an ancestor of local `main` (never a force-push); a defining card that is not
merged; a merged card marked for a different release; a fix-only release without
`--security-patch`; `--security-patch` on a MINOR bump; a failing `scripts/release_gate.sh`.

Without `--board` (outside contributors) the readiness checks are skipped and no readiness claim
is made.

## The guard

`scripts/git-hooks/pre-push` refuses any push to the public repo that is not exactly
`refs/heads/main` plus one `refs/tags/v*` pointing at the main being pushed — a branch, `main`
alone, a tag alone or a delete is blocked, in every spelling of the URL (https, `git@github.com:`
and `ssh://git@ssh.github.com:443/`). Forgejo pushes are untouched. `--no-verify` remains the
emergency hatch.
