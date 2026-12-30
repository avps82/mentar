"""The pre-commit ruff gate blocks when ruff cannot be found (card 615).

    .venv/bin/python -m pytest tests/tools/test_pre_commit_ruff.py
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

HOOK = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "git-hooks" / "pre-commit"


def _gate(tmp_path, ruff_exit: int | None, **env):
    """Run only the hook's ruff section, in a throwaway repo, with a stub PATH."""
    text = HOOK.read_text(encoding="utf-8")
    section = text[text.index('RUFF=""'):text.index("# 4) Doc-path gate")]
    repo, stubs = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    stubs.mkdir()
    for tool in ("git", "dirname"):
        os.symlink(shutil.which(tool), stubs / tool)
    if ruff_exit is not None:
        (stubs / "ruff").write_text(f"#!/bin/sh\nexit {ruff_exit}\n")
        (stubs / "ruff").chmod(0o755)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return subprocess.run([shutil.which("bash"), "-c", section], cwd=repo, capture_output=True, text=True,
                          env={"PATH": str(stubs), "HOME": str(tmp_path), **env})


@pytest.mark.parametrize("ruff_exit,expected", [(0, 0), (1, 1)])
def test_ruff_decides_when_it_is_there(tmp_path, ruff_exit, expected):
    assert _gate(tmp_path, ruff_exit).returncode == expected


def test_no_ruff_anywhere_blocks_and_says_how_to_install(tmp_path):
    done = _gate(tmp_path, None)
    assert done.returncode == 1 and 'pip install -c constraints.txt -e ".[dev]"' in done.stderr


def test_a_human_can_override_once(tmp_path):
    done = _gate(tmp_path, None, MENTAR_SKIP_RUFF="1")
    assert done.returncode == 0 and "UNCHECKED" in done.stderr
