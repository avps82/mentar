"""tools/release.sh — feature-driven public releases (Turnstone 410).

Bash driven through subprocess against throwaway repos in tmp_path: a bare
"public" remote and a bare "forgejo" remote (origin), a working clone, and a
fixture board.yaml. No network.

    .venv/bin/python -m pytest tests/tools/test_release_script.py -q
"""

from __future__ import annotations

import os
import pathlib
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
RELEASE = REPO / "scripts" / "release.sh"
PREPUSH = REPO / "scripts" / "git-hooks" / "pre-push"

import itertools  # noqa: E402

_fixture_seq = itertools.count(1)

PUBLIC_URL = "file:///tmp/public-remote.git"  # overridden per-test via env
FORGEJO_URL = "file:///tmp/forgejo-remote.git"  # overridden per-test via env

GATE_OK = b"0000000000000000000000000000000000000000"  # stamped by the fake gate


class Repo:
    """A working clone plus two bare remotes: origin (forgejo) and public."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.root = tmp_path / "work"
        self.forgejo = tmp_path / "forgejo.git"
        self.public = tmp_path / "public.git"
        for p in (self.forgejo, self.public):
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(p)], check=True)
        self.root.mkdir(parents=True, exist_ok=True)

    def commit(self, msg: str, files: dict[str, str] | None = None) -> str:
        for name, content in (files or {}).items():
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        # --allow-empty: some fixture steps commit a tree whose content was
        # already staged (e.g. the release-tooling files written pre-init).
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", msg], cwd=self.root, check=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def push_all(self) -> None:
        # Mirror the local repo to BOTH remotes: main (and any tags).
        subprocess.run(["git", "push", "-q", "--all", str(self.forgejo)], cwd=self.root, check=True)
        subprocess.run(["git", "push", "-q", "--all", str(self.public)], cwd=self.root, check=True)
        # --all pushes branches only; the release script's "tag already exists"
        # checks read tags on the remotes, so mirror those too.
        subprocess.run(["git", "push", "-q", "--tags", str(self.forgejo)], cwd=self.root, check=True)
        subprocess.run(["git", "push", "-q", "--tags", str(self.public)], cwd=self.root, check=True)

    def push_forgejo_only(self) -> None:
        """Advance Forgejo (origin) but NOT the public remote: that is the real
        pre-release state (Forgejo main is ahead of GitHub), and it makes a publish
        move something -- if both remotes were already level, `--publish` could do
        nothing for main and still look like it worked."""
        subprocess.run(["git", "push", "-q", "--all", str(self.forgejo)], cwd=self.root, check=True)
        subprocess.run(["git", "push", "-q", "--tags", str(self.forgejo)], cwd=self.root, check=True)

    def stamp_gate(self) -> None:
        # Write the gate stamp at HEAD without touching the tree (it is
        # gitignored) or any remote: the pre-push hook and release.sh's gate
        # both read .gate-passed, and the fixture's own push_all calls need it.
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root, check=True,
                             capture_output=True, text=True).stdout.strip()
        (self.root / ".gate-passed").write_text(sha + "\n")

    def push_to(self, url: str, ref: str, sha: str) -> None:
        subprocess.run(["git", "push", "-q", url, f"{sha}:{ref}"], cwd=self.root, check=True)

    def merge(self, branch: str) -> None:
        """Merge a branch into main with a '... from BRANCH into main' subject,
        matching the Forgejo merge-commit shape the card parser keys on."""
        subprocess.run(["git", "checkout", "-q", "main"], cwd=self.root, check=True)
        subject = f"Merge pull request #1 from avps82/{branch}: from {branch} into main"
        subprocess.run(["git", "merge", "--no-ff", "-m", subject, branch], cwd=self.root, check=True)

    def env(self, public_url: str | None = None, forgejo_url: str | None = None) -> dict:
        env = dict(os.environ)
        env["MENTAR_PUBLIC_REMOTE"] = public_url or str(self.public)
        env["PATH"] = str(self.root / "bin") + os.pathsep + env["PATH"]
        return env

    def fake_gate(self) -> None:
        """Pass release.sh's gate step without running the 22-minute suite.
        The stub gate is already committed as `exit 0` (make_repo), so this only
        writes the .gate-passed stamp at the current HEAD (gitignored, so the
        tree stays clean). It must NOT touch any tracked file: a modified
        tracked file makes the tree dirty and release.sh refuses."""
        self.stamp_gate()


BOARD = """projects:
  - name: mentar
    state: active
backlog:
  mentar:
    - {id: 901-mentar-feature-a, title: "901 release: feature A", type: review, status: ready, release: v0.2.0-preview}
    - {id: 902-mentar-fix-a, title: "902 fix A, release: soon (with a comma)", type: fix, status: ready}
    - {id: 903-mentar-feature-b, title: "903 feature B", type: review, status: idea, release: v0.2.1-preview}
    - {id: 904-mentar-fix-only, title: "904 fix only", type: fix, status: ready, release: v0.2.2-preview}
"""


def make_repo(tmp_path: pathlib.Path, *, feature_a: bool = True, feature_b: bool = False,
              fix_a: bool = True, fix_only: bool = False, plain: bool = True) -> Repo:
    """Build the fixture history: main + tag v0.1.1-preview, then the merge
    commits for the requested cards on main. Both remotes mirror it."""
    r = Repo(tmp_path)
    # The script under test cds to its own repo root (line 31), so the fixture
    # copies the REAL release.sh and pre-push hook into the throwaway repo's
    # scripts/ tree and the tests invoke THOSE copies: every git call from the
    # scripts then resolves to this throwaway repo, not the real one. The git
    # dir lives OUTSIDE the worktree (--separate-git-dir; this sandbox's mv of
    # .git leaves a stale pointer, init does the relocation in one step), and
    # the fixture's .gitignore keeps the gate stamp out of the tree so the
    # release script's clean-tree precondition holds while .gate-passed exists.
    (r.root / "src").mkdir(parents=True)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.1.0.dev0"\n')
    (r.root / ".gitignore").write_text(".gate-passed\ndist/\n")
    (r.root / "scripts").mkdir()
    (r.root / "scripts" / "release.sh").write_text(RELEASE.read_text())
    (r.root / "scripts" / "release.sh").chmod(0o755)
    (r.root / "scripts" / "git-hooks").mkdir()
    (r.root / "scripts" / "git-hooks" / "pre-push").write_text(PREPUSH.read_text())
    (r.root / "scripts" / "git-hooks" / "pre-push").chmod(0o755)
    # The stub gate is COMMITTED as a passing one. It is a tracked file, so
    # rewriting it later (the old fake_gate did) shows up as a modification and
    # release.sh's clean-tree precondition refused every test before it reached
    # the behaviour under test (14 of 18 failed that way). The real 22-minute
    # gate is never run here; only the stamp matters (see stamp_gate).
    (r.root / "scripts" / "release_gate.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    (r.root / "scripts" / "release_gate.sh").chmod(0o755)
    # A bare remote refuses pushes that would delete a branch it still serves:
    # the fixture's public main is replaced once by a divergent line (the
    # rewind test), so receive.denyDeleteCurrent is relaxed on that fixture
    # remote only.
    subprocess.run(["git", "config", "receive.denyDeleteCurrent", "ignore"], cwd=r.public, check=True)
    r.gitdir = tmp_path / "gitdir"
    subprocess.run(
        ["git", "init", "-q", "-b", "main", "--separate-git-dir", str(r.gitdir), str(r.root)],
        check=True,
    )
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=r.root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=r.root, check=True)
    subprocess.run(["git", "remote", "add", "origin", str(r.forgejo)], cwd=r.root, check=True)
    r.commit("chore: base", {"pyproject.toml": '[project]\nversion = "0.1.0.dev0"\n'})
    r.commit("chore: release tooling")
    # The previous release: tag main, then continue.
    r.commit("feat: the 0.1.1 work", {"src/a.txt": "a\n"})
    subprocess.run(["git", "tag", "a", "-m", "old tag"], cwd=r.root, check=True)  # decoy, not v-shaped
    subprocess.run(["git", "tag", "v0.1.1-preview", "-m", "v0.1.1"], cwd=r.root, check=True)
    r.commit("chore: post-0.1.1 work", {"src/b.txt": "b\n"})

    # NOTE the branch names drop the project ("ts/901-feature-a") while the board ids
    # carry it ("901-mentar-feature-a"): that is the real shape (ts/392-pinned-install vs
    # 392-mentar-pinned-install). The first version of these fixtures used the SAME
    # string for both, which hid a bug that refused the very first real release.
    def card_branch(slug: str, files: dict[str, str]) -> str:
        subprocess.run(["git", "checkout", "-q", "-b", f"ts/{slug}", "main"], cwd=r.root, check=True)
        r.commit(f"feat: {slug}", files)
        subprocess.run(["git", "checkout", "-q", "main"], cwd=r.root, check=True)
        return f"ts/{slug}"

    if feature_a:
        r.merge(card_branch("901-feature-a", {"src/fa.txt": "fa\n"}))
    if fix_a:
        r.merge(card_branch("902-fix-a", {"src/fa-fix.txt": "fa\n"}))
    if feature_b:
        r.merge(card_branch("903-feature-b", {"src/fb.txt": "fb\n"}))
    if fix_only:
        r.merge(card_branch("904-fix-only", {"src/fc.txt": "fc\n"}))
    if plain:
        r.commit("fix: untracked fix (no card)", {"src/plain.txt": "plain\n"})

    r.push_all()
    # The gate stamp is gitignored (committed above), so writing it leaves the
    # tree clean and local main in sync with origin — release.sh checks both
    # BEFORE its gate step, and the pre-push hook needs it for any push.
    r.stamp_gate()
    return r


def run_release(r: Repo, version: str, *args: str) -> subprocess.CompletedProcess:
    # The fixture's own copy of the script: it cd's to its own repo root, so
    # invoking the real /projects/mentar copy would run against the real repo.
    return subprocess.run(
        ["bash", str(r.root / "scripts" / "release.sh"), version, *args],
        cwd=r.root, env=r.env(), capture_output=True, text=True,
    )


# ── Preconditions ─────────────────────────────────────────────────────────────

def test_existing_tag_refused(tmp_path):
    r = make_repo(tmp_path)
    # Bump pyproject first: the tag check runs before the version check, and a
    # mismatched pyproject would be the refusal that fires instead.
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.1.1"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.1.1-preview")
    assert res.returncode != 0
    assert "already exists" in res.stderr

def test_version_mismatch_refused(tmp_path):
    r = make_repo(tmp_path)
    res = run_release(r, "v0.2.0-preview")
    assert res.returncode != 0
    assert "pyproject.toml version" in res.stderr

def test_bad_version_shape_refused(tmp_path):
    r = make_repo(tmp_path)
    res = run_release(r, "0.2.0-preview")  # missing v
    assert res.returncode != 0
    assert "bad version" in res.stderr

def test_behind_public_main_refused(tmp_path):
    r = make_repo(tmp_path)
    # Forgejo advanced past the public remote (a hand-typed push is NOT how
    # publishing happens anymore, so the public main can lag).
    subprocess.run(["git", "push", "-q", "--all", str(r.forgejo)], cwd=r.root, check=True)
    (r.root / "src").mkdir(exist_ok=True)
    r.commit("feat: forgejo-only advance", {"src/adv.txt": "adv\n"})
    subprocess.run(["git", "push", "-q", "--all", str(r.forgejo)], cwd=r.root, check=True)
    # A LAGGING public main (an ancestor of local main) is a legal fast-forward,
    # not a rewind: publishing moves it forward, so it must NOT be refused.
    # The refusal fires when public main has a commit local main never had — a
    # divergence that a fast-forward-only push would rewind.
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview")
    assert res.returncode == 0, res.stderr
    (tmp_path / "div").mkdir()
    r2 = make_repo(tmp_path / "div", plain=False)
    (r2.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r2.commit("chore: bump pyproject")
    r2.push_all()
    r2.fake_gate()
    # Diverge the public main: a scratch clone of the public remote, one
    # commit of its own, force-pushed onto the throwaway public remote (the
    # --force is against the fixture's bare remote, never a real one). The
    # release is run with no --board (readiness skipped), so the ancestor
    # check is the refusal.
    sub = tmp_path / "pubwork"
    subprocess.run(["git", "clone", "-q", str(r2.public), str(sub)], check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=sub, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=sub, check=True)
    (sub / "x.txt").write_text("diverged\n")
    subprocess.run(["git", "add", "-A"], cwd=sub, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "divergent public main"], cwd=sub, check=True)
    subprocess.run(["git", "push", "-q", "--force", str(r2.public), "main"], cwd=sub, check=True)
    res2 = run_release(r2, "v0.2.0-preview")
    assert res2.returncode != 0
    assert "rewind" in res2.stderr

# ── Board readiness ───────────────────────────────────────────────────────────

def write_board(r: Repo, board: str = BOARD) -> pathlib.Path:
    p = r.root / "board.yaml"
    p.write_text(board)
    return p

def test_dry_run_ready_releases_notes(tmp_path):
    r = make_repo(tmp_path)
    write_board(r)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject to 0.2.0")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode == 0, res.stderr
    notes = r.root / "dist" / "release-notes-v0.2.0-preview.md"
    assert notes.exists()
    text = notes.read_text()
    assert "## Features" in text and "901-mentar-feature-a" in text
    assert "## Fixes and other changes" in text and "902-mentar-fix-a" in text
    assert text.count("untracked fix") == 1
    # Dry run pushes nothing: remotes unchanged.
    for remote in (r.forgejo, r.public):
        out = subprocess.run(["git", "ls-remote", str(remote)], check=True, capture_output=True, text=True).stdout
        assert "v0.2.0-preview" not in out
        assert "0.2.0" not in out  # no pyproject bump pushed either

def test_defining_card_unmerged_refused(tmp_path):
    r = make_repo(tmp_path, feature_a=False)  # 901 not merged
    write_board(r)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode != 0
    assert "not ready" in res.stderr and "901-mentar-feature-a" in res.stderr

def test_release_page_is_the_plain_notes_without_front_matter(tmp_path):
    r = make_repo(tmp_path)
    write_board(r)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    (r.root / "docs" / "releases").mkdir(parents=True, exist_ok=True)
    (r.root / "docs" / "releases" / "v0.2.0-preview.md").write_text(
        "---\ntype: Mentar Release Notes\n---\n\n# Mentar v0.2.0-preview\n\n---\n\nPlain words.\n")
    r.commit("chore: notes and version")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode == 0, res.stderr
    page = (r.root / "dist" / "release-page-v0.2.0-preview.md").read_text()
    assert page.lstrip().startswith("# Mentar v0.2.0-preview")
    assert "type:" not in page and "Plain words." in page and "---" in page


def merge_titled(r: Repo, branch: str, title: str, path: str) -> None:
    """A card built on a non-ts branch: only the pull request title names it."""
    subprocess.run(["git", "checkout", "-q", "-b", branch, "main"], cwd=r.root, check=True)
    r.commit(f"feat: {branch}", {path: "x\n"})
    subprocess.run(["git", "checkout", "-q", "main"], cwd=r.root, check=True)
    subject = f"Merge pull request '{title}' (#9) from {branch} into main"
    subprocess.run(["git", "merge", "-q", "--no-ff", "-m", subject, branch], cwd=r.root, check=True)

@pytest.mark.parametrize("mention", ["(card 901)", "(cards 901/999)"])
def test_card_named_in_pr_title_counts_as_merged(tmp_path, mention):
    r = make_repo(tmp_path, feature_a=False)
    merge_titled(r, "feat/a", f"Feature A {mention}", "src/fa.txt")
    write_board(r)
    r.commit("chore: bump pyproject", {"pyproject.toml": '[project]\nversion = "0.2.0"\n'})
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode == 0, res.stderr
    notes = (r.root / "dist" / "release-notes-v0.2.0-preview.md").read_text()
    assert "901-mentar-feature-a" in notes
    assert "- 999" not in notes
    assert f"- Feature A {mention}" in notes and "Merge pull request '" not in notes

def test_card_named_in_pr_title_for_other_version_refused(tmp_path):
    r = make_repo(tmp_path)
    merge_titled(r, "feat/b", "Feature B (card 903)", "src/fb.txt")
    write_board(r)
    r.commit("chore: bump pyproject", {"pyproject.toml": '[project]\nversion = "0.2.0"\n'})
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode != 0
    assert "belongs to v0.2.1-preview" in res.stderr

@pytest.mark.parametrize("also_merged", [False, True])
def test_reverted_card_does_not_count_as_merged(tmp_path, also_merged):
    r = make_repo(tmp_path, feature_a=False)
    if also_merged:
        merge_titled(r, "feat/a", "Feature A (card 901)", "src/fa.txt")
    merge_titled(r, "revert/a", 'Revert "Feature A (card 901)"', "src/undo.txt")
    write_board(r)
    r.commit("chore: bump pyproject", {"pyproject.toml": '[project]\nversion = "0.2.0"\n'})
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode != 0
    assert "not ready" in res.stderr

def test_merged_card_marked_for_other_version_refused(tmp_path):
    r = make_repo(tmp_path, feature_b=True)  # 903 merged but release: v0.2.1
    write_board(r)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode != 0
    assert "903-mentar-feature-b" in res.stderr and "belongs to v0.2.1-preview" in res.stderr

def test_unmarked_merged_fix_listed_not_refused(tmp_path):
    # 902 has no release: key; it must ride along, listed, no refusal.
    r = make_repo(tmp_path, fix_a=True)
    write_board(r)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode == 0, res.stderr
    assert "902-mentar-fix-a" in (r.root / "dist" / "release-notes-v0.2.0-preview.md").read_text()
    assert "902 fix A, release: soon (with a comma)" in (r.root / "dist" / "release-notes-v0.2.0-preview.md").read_text(), "a title with a comma was cut"

def test_fix_only_without_security_patch_refused(tmp_path):
    r = make_repo(tmp_path, feature_a=False, fix_a=False, fix_only=True)  # only 904, type fix
    write_board(r)  # BOARD already marks 904 (type fix) for v0.2.2-preview
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.2"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.2-preview", "--board", str(r.root / "board.yaml"))
    assert res.returncode != 0
    assert "--security-patch" in res.stderr

def test_fix_only_with_security_patch_ok(tmp_path):
    r = make_repo(tmp_path, feature_a=False, fix_a=False, fix_only=True)
    write_board(r)  # BOARD already marks 904 (type fix) for v0.2.2-preview
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.2"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.2-preview", "--board", str(r.root / "board.yaml"), "--security-patch")
    assert res.returncode == 0, res.stderr

def test_security_patch_on_feature_release_refused(tmp_path):
    r = make_repo(tmp_path)
    write_board(r)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"), "--security-patch")
    assert res.returncode != 0
    assert "--security-patch" in res.stderr

def test_no_board_skips_readiness(tmp_path):
    r = make_repo(tmp_path)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject")
    r.push_all()
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview")
    assert res.returncode == 0, res.stderr
    assert "readiness" in (r.root / "dist" / "release-notes-v0.2.0-preview.md").read_text()

# ── --publish: ONE atomic push of main + tag ─────────────────────────────────

def test_publish_one_atomic_push(tmp_path):
    r = make_repo(tmp_path)
    # Recording pre-receive hook on the public remote: every push appends the
    # refs it received, so a test can prove main and the tag arrived TOGETHER.
    log = r.public.parent / "pushes.log"
    hook = r.public / "hooks" / "pre-receive"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        "#!/usr/bin/env bash\n"
        f'while read -r old new ref; do echo "$ref"; done >> {log}\n'
    )
    hook.chmod(0o755)
    write_board(r)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject")
    r.push_forgejo_only()   # public lags: the publish must move main
    r.fake_gate()
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"), "--publish")
    assert res.returncode == 0, res.stderr + res.stdout
    refs = log.read_text().split()
    assert refs.count("refs/heads/main") == 1
    assert refs.count("refs/tags/v0.2.0-preview") == 1
    # Both refs in the SAME push: the log has exactly one entry per ref and
    # the public remote's main now equals the local one.
    pub_main = subprocess.run(["git", "ls-remote", str(r.public), "main"], check=True,
                              capture_output=True, text=True).stdout.split()[0]
    assert pub_main == subprocess.run(["git", "rev-parse", "main"], cwd=r.root,
                                      check=True, capture_output=True, text=True).stdout.strip()
    # The tag OBJECT sha (annotated) is unrelated to the commit sha; the
    # dereferenced ^{commit} sha is what must equal the published main.
    tag_commit = subprocess.run(["git", "ls-remote", str(r.public),
                                 "refs/tags/v0.2.0-preview^{}"],
                                check=True, capture_output=True, text=True).stdout.split()[0]
    assert tag_commit == pub_main
    # Tag also on origin.
    assert "v0.2.0-preview" in subprocess.run(["git", "ls-remote", "--tags", str(r.forgejo)],
                                              check=True, capture_output=True, text=True).stdout

def test_publish_is_all_or_nothing(tmp_path):
    # What --atomic actually guarantees: if the public remote refuses ONE ref, the
    # other must not move either. A per-ref `update` hook rejects the tag; without
    # --atomic main would still advance and GitHub would carry a release's code
    # with no tag.
    r = make_repo(tmp_path)
    hook = r.public / "hooks" / "update"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) echo "tag refused" >&2; exit 1;; esac\nexit 0\n')
    hook.chmod(0o755)
    write_board(r)
    (r.root / "pyproject.toml").write_text('[project]\nversion = "0.2.0"\n')
    r.commit("chore: bump pyproject")
    r.push_forgejo_only()   # public lags: the publish must move main
    r.fake_gate()
    before = subprocess.run(["git", "ls-remote", str(r.public), "main"], check=True,
                            capture_output=True, text=True).stdout.split()[0]
    res = run_release(r, "v0.2.0-preview", "--board", str(r.root / "board.yaml"), "--publish")
    assert res.returncode != 0
    after = subprocess.run(["git", "ls-remote", str(r.public), "main"], check=True,
                           capture_output=True, text=True).stdout.split()[0]
    assert after == before, "main moved on the public remote although the tag was refused"


# ── pre-push guard on the public remote ──────────────────────────────────────

def prep_prepush(r: Repo) -> None:
    """Give the clone a gate stamp + a working pre-push hook path."""
    subprocess.run(["git", "config", "core.hooksPath", "scripts/git-hooks"], cwd=r.root, check=True)
    (r.root / "bin").mkdir(exist_ok=True)
    (r.root / "bin" / "gitleaks").write_text("#!/usr/bin/env bash\nexit 0\n")
    (r.root / "bin" / "gitleaks").chmod(0o755)
    r.fake_gate()

def run_prepush(r: Repo, remote_url: str, *refs: str, deletes: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    """Run the hook the way git does: `pre-push <remote-name> <remote-url>`, and on
    stdin ONE line per ref, FOUR fields: local-ref local-sha remote-ref remote-sha.
    The URL is NOT on stdin. `refs` are pushed at the commit each ref names;
    `deletes` are remote refs being deleted (local sha all zeros). The fixture's
    own hook copy runs (the real one's git calls would resolve to the real repo)."""
    zero = "0" * 40
    rows = []
    for ref in refs:
        sha = subprocess.run(["git", "rev-parse", f"{ref}^{{commit}}"], cwd=r.root, check=True,
                             capture_output=True, text=True).stdout.strip()
        rows.append(f"{ref} {sha} {ref} {zero}")
    for ref in deletes:
        rows.append(f"(delete) {zero} {ref} {'1' * 40}")
    return subprocess.run(
        ["bash", str(r.root / "scripts" / "git-hooks" / "pre-push"), "origin", remote_url],
        cwd=r.root, env=r.env(), input="\n".join(rows) + "\n",
        capture_output=True, text=True,
    )

def test_prepush_refuses_branch_only_to_public(tmp_path):
    r = make_repo(tmp_path)
    prep_prepush(r)
    subprocess.run(["git", "checkout", "-q", "-b", "feature-branch", "main"], cwd=r.root, check=True)
    r.commit("feat: branch work", {"src/br.txt": "br\n"})
    res = run_prepush(r, str(r.public), "refs/heads/feature-branch")
    assert res.returncode != 0
    assert "release.sh" in res.stderr

def test_prepush_refuses_main_only_to_public(tmp_path):
    r = make_repo(tmp_path)
    prep_prepush(r)
    res = run_prepush(r, str(r.public), "refs/heads/main")
    assert res.returncode != 0
    assert "release.sh" in res.stderr

def test_prepush_refuses_tag_only_to_public(tmp_path):
    r = make_repo(tmp_path)
    prep_prepush(r)
    subprocess.run(["git", "tag", "-a", "v0.2.0-preview", "-m", "x"], cwd=r.root, check=True)
    res = run_prepush(r, str(r.public), "refs/tags/v0.2.0-preview")
    assert res.returncode != 0
    assert "release.sh" in res.stderr

def test_prepush_allows_main_plus_tag_to_public(tmp_path):
    r = make_repo(tmp_path)
    prep_prepush(r)
    subprocess.run(["git", "tag", "-a", "v0.2.0-preview", "-m", "x"], cwd=r.root, check=True)
    res = run_prepush(r, str(r.public), "refs/heads/main", "refs/tags/v0.2.0-preview")
    assert res.returncode == 0, res.stderr

def test_prepush_allows_forgejo_pushes(tmp_path):
    r = make_repo(tmp_path)
    prep_prepush(r)
    res = run_prepush(r, str(r.forgejo), "refs/heads/main")
    assert res.returncode == 0, res.stderr


def test_prepush_refuses_a_delete_only_push_to_public(tmp_path):
    # The hook's "only deletes -> nothing to check" early exit must not wave
    # through `git push github :main` -- the public check runs before it.
    r = make_repo(tmp_path)
    prep_prepush(r)
    res = run_prepush(r, str(r.public), deletes=("refs/heads/main",))
    assert res.returncode != 0
    assert "release.sh" in res.stderr


def test_prepush_recognises_every_github_spelling_of_the_public_repo(tmp_path):
    # This network blocks SSH on 22, so pushes go over ssh.github.com:443. A guard
    # that only knew the https URL would be bypassed by switching protocol.
    r = make_repo(tmp_path)
    prep_prepush(r)
    for url in ("https://github.com/avps82/mentar.git",
                "https://github.com/avps82/mentar",
                "git@github.com:avps82/mentar.git",
                "ssh://git@ssh.github.com:443/avps82/mentar.git",
                "HTTPS://GitHub.com/AVPS82/Mentar.git"):
        res = run_prepush(r, url, "refs/heads/main")      # main alone: must be refused
        assert res.returncode != 0, url
        assert "release.sh" in res.stderr, url


def test_prepush_tag_must_point_at_the_main_being_pushed(tmp_path):
    r = make_repo(tmp_path)
    prep_prepush(r)
    subprocess.run(["git", "tag", "-a", "v0.2.0-preview", "-m", "x", "HEAD~1"], cwd=r.root, check=True)
    res = run_prepush(r, str(r.public), "refs/heads/main", "refs/tags/v0.2.0-preview")
    assert res.returncode != 0
    assert "does not point at" in res.stderr


def test_prepush_does_not_treat_a_lookalike_repo_as_public(tmp_path):
    r = make_repo(tmp_path)
    prep_prepush(r)
    res = run_prepush(r, "https://github.com/avps82/mentar-fork.git", "refs/heads/main")
    assert res.returncode == 0, res.stderr
