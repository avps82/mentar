#!/usr/bin/env bash
# Mentar release cutter — feature-driven public releases.
#
#   ./scripts/release.sh <version> [--board PATH] [--security-patch] [--publish]
#
# A release is DEFINED by the board cards carrying `release: <version>` (the
# defining cards: a feature's design + build cards). It is ready when every
# defining card is merged. Every other card merged into Forgejo main since the
# last tag RIDES ALONG (fixes and chores) — never marked, never warned about.
# One public push per release: main + tag, together, atomic, never per card.
#
# DRY RUN by default: verifies the preconditions, builds the release notes and
# writes dist/release-notes-<version>.md (gitignored), prints the notes, runs
# the gate. It touches nothing on any remote.
#
# --publish: annotated tag with the notes as its message, then ONE
#   `git push --atomic <public-url> main refs/tags/<version>`, then the tag to
#   origin. Both refs or neither.
#
# The one exception: a fix-only release is allowed for SECURITY fixes, cut with
# --security-patch (it bumps PATCH, not MINOR). First use: v0.1.2-preview
# (cards 392-395 + 410).
#
# Version mapping (docs/RELEASING.md): the tag is `v<version>`; pyproject's
# `version` must equal the version WITHOUT the leading `v` and WITHOUT any
# `-suffix` (so `v0.1.2-preview` maps to pyproject `0.1.2`).
#
# No token lives in this script. Pradeep runs --publish with his own
# credentials; a worker never does.
set -uo pipefail
cd "$(dirname "$0")/.."

VERSION=""
BOARD=""
SECURITY_PATCH=0
PUBLISH=0
while [ $# -gt 0 ]; do
  case "$1" in
    --board)          BOARD="${2:-}"; shift 2 ;;
    --security-patch) SECURITY_PATCH=1; shift ;;
    --publish)        PUBLISH=1; shift ;;
    -*)               echo "usage: release.sh <version> [--board PATH] [--security-patch] [--publish]" >&2; exit 2 ;;
    *)                VERSION="$1"; shift ;;
  esac
done

# ── Preconditions (one line each, refuse) ───────────────────────────────────
die() { echo "RELEASE REFUSED: $1" >&2; exit 1; }

[ -n "$VERSION" ] || die "no <version> given. usage: release.sh <version> [--board PATH] [--security-patch] [--publish]"
echo "$VERSION" | grep -qE '^v[0-9]+\.[0-9]+\.[0-9]+(-[a-z0-9.]+)?$' \
  || die "bad version '$VERSION' (expected vN.N.N with an optional -suffix, e.g. v0.2.0-preview)"

# symbolic-ref (not a .git/HEAD peek): works when .git is a pointer file, and
# stays main-only — a release cuts main, nothing else.
git symbolic-ref --short HEAD 2>/dev/null | grep -qx main \
  || die "must be run on main (currently: $(git symbolic-ref --short HEAD 2>/dev/null || git rev-parse --short HEAD 2>/dev/null || echo unknown))"
[ -z "$(git status --porcelain)" ] \
  || die "the working tree is dirty — commit or stash first (a release cuts what is committed)"
git fetch origin --quiet \
  || die "cannot fetch origin — preconditions need an up-to-date view of Forgejo main"
[ "$(git rev-parse main)" = "$(git rev-parse origin/main)" ] \
  || die "local main ($(git rev-parse --short main)) != origin/main ($(git rev-parse --short origin/main)) — pull first"

# The public remote.
PUBLIC_URL="${MENTAR_PUBLIC_REMOTE:-https://github.com/avps82/mentar.git}"

# The tag must be on NEITHER remote (a re-cut release is not allowed).
if git ls-remote --tags origin "refs/tags/$VERSION" 2>/dev/null | grep -q "refs/tags/$VERSION$"; then
  die "tag $VERSION already exists on origin"
fi
if git ls-remote --tags "$PUBLIC_URL" "refs/tags/$VERSION" 2>/dev/null | grep -q "refs/tags/$VERSION$"; then
  die "tag $VERSION already exists on the public remote"
fi

# pyproject's version must equal the tag version without the `v` and without a
# -suffix (docs/RELEASING.md carries the mapping).
PY=".venv/bin/python"; [ -x "$PY" ] || PY="python3"
PYPROJ_VERSION=$("$PY" - <<'EOF'
import re, pathlib
text = pathlib.Path("pyproject.toml").read_text()
m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
print(m.group(1) if m else "")
EOF
)
WANT_VERSION="${VERSION#v}"; WANT_VERSION="${WANT_VERSION%%-*}"
[ -n "$PYPROJ_VERSION" ] && [ "$PYPROJ_VERSION" = "$WANT_VERSION" ] \
  || die "pyproject.toml version is '$PYPROJ_VERSION' but $VERSION maps to '$WANT_VERSION' — bump pyproject first (docs/RELEASING.md)"

git ls-remote --heads "$PUBLIC_URL" main >/dev/null 2>&1 \
  || die "cannot reach the public remote at $PUBLIC_URL (MENTAR_PUBLIC_REMOTE)"
PUBLIC_MAIN=$(git ls-remote --heads "$PUBLIC_URL" main | awk '{print $1}')
[ -n "$PUBLIC_MAIN" ] || die "no main on the public remote"
git merge-base --is-ancestor "$PUBLIC_MAIN" main \
  || die "public main ($(git rev-parse --short "$PUBLIC_MAIN")) is not an ancestor of local main — a push would rewind GitHub (no --force here, ever)"

# The previous tag: the newest vN.N.N(-suffix) tag reachable from main.
LAST_TAG=$(git tag --merged main --sort=-v:refname | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+' | head -1 || true)
RANGE_START="${LAST_TAG:-$(git rev-list --max-parents=0 main)}"

# ── Card set: merge commits '... from ts/NNN-slug into main' in the range ───
# One regex; the parsing is unit-tested in tests/tools/test_release_script.py.
# --first-parent: the merge commits AND any commit made directly on main, but not
# the card branches' own commits (those are the cards, already counted via their merge).
COMMITS=$(git log --first-parent --format='%H %s' "$RANGE_START..main")
CARDS=$(printf '%s\n' "$COMMITS" | grep -oE 'from ts/[0-9]+-[a-z0-9-]+ into main' | sed -E 's/^from ts\///; s/ into main$//' | sort -u)
# CARDS holds the branch id without the ts/ prefix ("392-pinned-install").
#
# That is NOT the board's id ("392-mentar-pinned-install"): a branch drops the project,
# the board id keeps it. The card NUMBER is the key both share (and the one the runner
# itself uses), so with a board every merged card is re-expressed by its board id and
# every comparison below -- and the notes -- use that one form. Without a board there is
# nothing to map to, so the branch id stays. Prefer the project's own id when a number
# repeats across projects on the shared board.
if [ -n "$BOARD" ] && [ -f "$BOARD" ] && [ -n "$CARDS" ]; then
  MAPPED=""
  for c in $CARDS; do
    num="${c%%-*}"
    bid=$(grep -oE "id: *${num}-mentar-[a-z0-9-]+" "$BOARD" | head -1 | sed -E 's/^id: *//')
    [ -n "$bid" ] || bid=$(grep -oE "id: *${num}-[a-z0-9-]+" "$BOARD" | head -1 | sed -E 's/^id: *//')
    MAPPED="${MAPPED}${bid:-$c}"$'\n'
  done
  CARDS=$(printf '%s' "$MAPPED" | sed '/^$/d' | sort -u)
fi
# A card merged from a branch that is not ts/... still counts when the pull request
# title names it: "(card 412)" or "(cards 412/612)". Board needed, and only numbers
# that are a mentar card there. A card named by a "Revert ..." pull request never counts this way.
if [ -n "$BOARD" ] && [ -f "$BOARD" ]; then
  PR_TITLES=$(printf '%s\n' "$COMMITS" | grep -E '^[0-9a-f]{40} Merge pull request ' || true)
  named() { grep -oE '\(cards? [0-9]+(/[0-9]+)*\)' | grep -oE '[0-9]+' | sort -u; }
  REVERTED=$(printf '%s\n' "$PR_TITLES" | grep -E "request '?Revert " | named)
  for num in $(printf '%s\n' "$PR_TITLES" | grep -vE "request '?Revert " | named); do
    printf '%s\n' "$REVERTED" | grep -qx "$num" && continue
    bid=$(grep -oE "id: *${num}-mentar-[a-z0-9-]+" "$BOARD" | head -1 | sed -E 's/^id: *//')
    [ -z "$bid" ] || CARDS=$(printf '%s\n%s\n' "$CARDS" "$bid" | sed '/^$/d' | sort -u)
  done
fi
OTHER_SUBJECTS=$(printf '%s\n' "$COMMITS" | grep -vE 'from ts/[0-9]+-[a-z0-9-]+ into main$' | sed -E 's/^[0-9a-f]{40} //' | sed -E 's/^Merge pull request #[0-9]+ from [^ ]+ //' \
  | sed -E "s/^Merge pull request '(.*)' \(#[0-9]+\) from [^ ]+ into main$/\1/")
if [ -z "$COMMITS" ]; then OTHER_SUBJECTS=""; fi

# ── --board: readiness (skipped, with a note, for outside contributors) ─────
NOTES_TMP=$(mktemp)
trap 'rm -f "$NOTES_TMP"' EXIT
{
  echo "# Release $VERSION"
  echo
  [ -n "$LAST_TAG" ] && echo "Since $LAST_TAG — $(git rev-list --count "$RANGE_START..main") commits."
  echo
} > "$NOTES_TMP"

FEATURES=""
DEFINING_MERGED=0
DEFINING_IDS=""
if [ -n "$BOARD" ]; then
  [ -f "$BOARD" ] || die "board file not found: $BOARD"
  # The KEY is `, release: v<version>` -- preceded by a comma and shaped like a version.
  # A card TITLE can contain the words "release: something" (card 410's own title does),
  # and matching those as the key made the script refuse its own first release.
  # Defining cards: board lines with `release: <version>`.
  # One card per board line: capture the id, then require release: <version>
  # before the end of that card's fields (a greedy match here would run past
  # the card's closing brace into a later card's release: key).
  DEFINING_IDS=$(grep -oE 'id: *[0-9]+-[a-z0-9-]+[},].*, release: *'"$VERSION"'([^A-Za-z0-9.-]|$)' "$BOARD" | sed -E 's/^id: *//' | sed -E 's/[ ,}.].*//')
  if [ -z "$DEFINING_IDS" ]; then
    die "no board lines carry release: $VERSION — nothing defines this release"
  fi
  FEATURES=""
  MISSING=""
  for id in $DEFINING_IDS; do
    if printf '%s\n' "$CARDS" | grep -qx "$id"; then
      DEFINING_MERGED=$((DEFINING_MERGED + 1))
      title=$(grep -oE "id: *$id[^}]*" "$BOARD" | sed -E 's/^id: *[^,]+, *//' | grep -oE 'title: *"[^"]*"' | sed -E 's/^title: *"//; s/"$//')
      FEATURES="${FEATURES}- ${id}${title:+ — ${title}}
"
    else
      title=$(grep -oE "id: *$id[^}]*" "$BOARD" | grep -oE 'title: *"[^"]*"' | sed -E 's/^title: *"//; s/"$//')
      MISSING="${MISSING}card ${id} (${title:-untitled}) "
    fi
  done
  [ -z "$MISSING" ] || die "release $VERSION is not ready: ${MISSING}is not merged"
  # A merged card whose release: names a DIFFERENT version ships early — main
  # is linear, so refuse.
  WRONG_VERSION=""
  for id in $(printf '%s\n' "$CARDS" | while read -r c; do [ -n "$c" ] && echo "$c"; done); do
    line=$(grep -oE "id: *$id[^}]*" "$BOARD" || true)
    if [ -n "$line" ]; then
      other=$(printf '%s' "$line" | grep -oE ', release: *v[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.-]*' | head -1 | sed -E 's/^, release: *//')
      if [ -n "$other" ] && [ "$other" != "$VERSION" ]; then
        WRONG_VERSION="${WRONG_VERSION}card ${id} belongs to ${other} "
      fi
    fi
  done
  [ -z "$WRONG_VERSION" ] || die "$WRONG_VERSION— main is linear, so it would ship early"
  # Fix-only release needs --security-patch.
  ALL_FIX=1
  for id in $DEFINING_IDS; do
    line=$(grep -oE "id: *$id[^}]*" "$BOARD")
    printf '%s' "$line" | grep -qE 'type: *fix' || ALL_FIX=0
  done
  if [ "$ALL_FIX" -eq 1 ]; then
    [ "$SECURITY_PATCH" -eq 1 ] \
      || die "every defining card for $VERSION is type: fix — a fix-only release needs --security-patch; fixes otherwise ride along with the next feature release"
  else
    [ "$SECURITY_PATCH" -eq 0 ] \
      || die "--security-patch with a feature release: $VERSION has defining cards that are not type: fix"
  fi
  {
    echo "## Features"
    echo
    printf '%s' "$FEATURES"
    echo
    echo "_Release $VERSION is ready: every defining card is merged._"
  } >> "$NOTES_TMP"
else
  FEATURES="_(no board given — readiness not claimed; see docs/RELEASING.md)_"
  {
    echo "## Features"
    echo
    echo "$FEATURES"
  } >> "$NOTES_TMP"
fi

{
  echo "## Fixes and other changes"
  echo
  if [ -n "$CARDS" ]; then
    for id in $(printf '%s\n' "$CARDS" | sort -u); do
      # Defining cards are listed under ## Features; every other merged card
      # rides along here (no release: key of its own — one marked for another
      # release is refused above).
      if [ -n "$DEFINING_IDS" ] && printf '%s\n' "$DEFINING_IDS" | grep -qx "$id"; then
        continue
      fi
      # $BOARD may be empty (no --board): grep -oE with no file argument reads
      # stdin, so guard with -f and skip the lookup when there is no board.
      title=""
      if [ -n "$BOARD" ] && [ -f "$BOARD" ]; then
        title=$(grep -oE "id: *$id[^}]*" "$BOARD" | grep -oE 'title: *"[^"]*"' | sed -E 's/^title: *"//; s/"$//' || true)
      fi
      echo "- ${id}${title:+ — ${title}}"
    done
  fi
  # Commits without a card (fixes pushed without a merge commit) land here, in
  # both sections: the card-less change is a "fix", and it is also a commit.
  [ -n "$OTHER_SUBJECTS" ] && printf '%s\n' "$OTHER_SUBJECTS" | grep -v '^$' | sed 's/^/- /'
  [ -z "$CARDS" ] && [ -z "$OTHER_SUBJECTS" ] && echo "_(none — no commits since the last tag)_"
} >> "$NOTES_TMP"

# ── Notes out, gate, (publish) ──────────────────────────────────────────────
mkdir -p dist
cp "$NOTES_TMP" "dist/release-notes-${VERSION}.md"
# The card list above is the maintainer's record. What the public reads (tag message and
# release page) is the plain-language file when there is one, without its front matter.
PAGE="dist/release-notes-${VERSION}.md"
if [ -f "docs/releases/${VERSION}.md" ]; then
  PAGE="dist/release-page-${VERSION}.md"
  awk 'NR==1 && $0=="---" {front=1; next} front { if ($0=="---") front=0; next } {print}' \
    "docs/releases/${VERSION}.md" > "$PAGE"
fi
echo
cat "dist/release-notes-${VERSION}.md"
echo
echo "== release gate"
if ! bash scripts/release_gate.sh; then
  die "the gate failed — no release cut"
fi

[ "$PUBLISH" -eq 1 ] || { echo "DRY RUN complete — nothing was pushed. Re-run with --publish to cut $VERSION."; exit 0; }

echo
echo "== publishing $VERSION"
# whitespace cleanup only: the default would drop every "#" heading line.
git tag -a "$VERSION" --cleanup=whitespace -F "$PAGE"
# ONE atomic push: main + tag, both refs or neither. No --force exists on this
# path on purpose — a push from a repo that is behind rewinds GitHub (GOTCHAS).
git push --atomic "$PUBLIC_URL" main:refs/heads/main "refs/tags/$VERSION" \
  || die "the atomic push to the public remote failed — nothing was published"
git push origin "refs/tags/$VERSION" \
  || die "the tag did not reach origin — re-run: git push origin refs/tags/$VERSION"
echo
echo "Published $VERSION: main + tag on the public remote in one atomic push, tag on origin."
echo
echo "Next (GitHub UI or CLI):"
echo "  gh release create $VERSION --repo avps82/mentar --title $VERSION --notes-file $PAGE"
echo "  gh workflow run build-binary.yml --repo avps82/mentar --ref $VERSION"
echo "(build-binary.yml does not start by itself; it attaches the three binaries to the release.)"
