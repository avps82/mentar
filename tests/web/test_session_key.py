"""Per-install Flask session key (security review, 2026-11-25).

The session key used to fall back to a public string committed to the repo,
so EVERY install -- packaged binaries included -- signed session cookies
with a key anyone could read from the source. With `serve --lan` binding
0.0.0.0, that let any LAN visitor forge a session for any learner (the
cookie holds learner_uuid / subject / pinned_node). The fix generates a
key per install and persists it in a 0600 file under the data dir
(paths.session_key_path()); the SECRET_KEY environment variable still
overrides, as it always did.

These tests point the key file at a temp dir (the function's `path`
parameter), so they never touch a checkout's real data dir.

Inline smoke runner:
    python3 tests/web/test_session_key.py
"""

from __future__ import annotations

import importlib
import os
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))


def _fresh_app(key_file: str):
    """Reload mentar.web.app with SECRET_KEY unset and the key file pointed at
    `key_file`, and return (app_mod, the key the app signed with)."""
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest

        pytest.skip("flask not installed (web extra)")

    import mentar.web.app as app_mod

    os.environ.pop("SECRET_KEY", None)
    app_mod = importlib.reload(app_mod)
    return app_mod, app_mod._resolve_session_key(path=key_file), key_file


def test_two_fresh_data_dirs_get_different_keys(tmp_path):
    """The whole point: no two installs share a signing key."""
    import mentar.web.app as app_mod

    os.environ.pop("SECRET_KEY", None)
    app_mod = importlib.reload(app_mod)

    key1 = app_mod._resolve_session_key(path=str(tmp_path / "install-a" / "session_key"))
    key2 = app_mod._resolve_session_key(path=str(tmp_path / "install-b" / "session_key"))
    assert len(key1) == 64 and len(key2) == 64  # token_hex(32)
    assert key1 != key2, "two fresh installs must not share a session key"


def test_second_app_load_reuses_the_persisted_key(tmp_path):
    """A restart must sign with the SAME key, or every session cookie the
    family's devices hold stops validating (and the learner's progress
    pointer in the cookie becomes a stranger's)."""
    key_file = tmp_path / "data" / "session_key"
    app_mod, first, _ = _fresh_app(str(key_file))
    assert key_file.exists(), "first load must persist the key"

    app_mod, second, _ = _fresh_app(str(key_file))
    assert first == second, "a restarted app must reuse the persisted key"


def test_key_file_is_mode_0600(tmp_path):
    """The key file signs learner identity, so on a shared family computer
    only the owning account may read it (same standard as the .env that
    holds live API keys -- see inference/backend.py's chmod)."""
    if os.name != "posix":  # pragma: no cover
        import pytest

        pytest.skip("POSIX file modes only")

    key_file = tmp_path / "data" / "session_key"
    _fresh_app(str(key_file))
    mode = key_file.stat().st_mode & 0o777
    assert mode == 0o600, f"key file must be 0600, got {oct(mode)}"


def test_env_override_still_wins(tmp_path, monkeypatch):
    """Operators who set SECRET_KEY must keep working exactly as before."""
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest

        pytest.skip("flask not installed (web extra)")

    chosen = "a" * 64
    monkeypatch.setenv("SECRET_KEY", chosen)
    import mentar.web.app as app_mod

    importlib.reload(app_mod)
    try:
        key_file = tmp_path / "data" / "session_key"
        assert app_mod._resolve_session_key(path=str(key_file)) == chosen
        assert not key_file.exists(), "an env override must not also write a file"
    finally:
        monkeypatch.undo()
        importlib.reload(app_mod)


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
