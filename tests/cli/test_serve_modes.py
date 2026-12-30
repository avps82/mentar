"""`mentar serve` has two deliberately unequal modes.

Maintainer decision 2026-08-15: "we will ensure it can run in a desktop/laptop as
default... server host is going to be advanced setup and this needs to be clear."

So the default binds loopback and says so, and --lan states what it exposes at
startup rather than in a doc nobody opens. Neither mode is exercised by actually
binding a port here -- the server call is captured.

    python3 tests/cli/test_serve_modes.py
"""

from __future__ import annotations

import io
import pathlib
import sys
import types
from contextlib import redirect_stdout

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))


class _Args:
    def __init__(self, lan=False, port=5000, expose_admin=False):
        self.lan = lan
        self.port = port
        self.expose_admin = expose_admin


def _run(args, with_waitress=True):
    """Call _serve with the actual server calls captured, and return (output, calls)."""
    import mentar.cli.__main__ as cli

    calls = []
    fake_app = types.SimpleNamespace(run=lambda **kw: calls.append(("flask", kw)))
    fake_web = types.ModuleType("mentar.web.app")
    fake_web.app = fake_app
    fake_web.prepare_database = lambda: None
    # --lan tells the app which pages may leave this computer; capture that too,
    # so the test proves the CLI actually arms the guard rather than only printing
    # a reassuring line about it.
    fake_web.set_lan_mode = lambda enabled, expose_admin=False: calls.append(
        ("set_lan_mode", {"enabled": enabled, "expose_admin": expose_admin}))
    saved_web = sys.modules.get("mentar.web.app")
    saved_waitress = sys.modules.get("waitress")
    sys.modules["mentar.web.app"] = fake_web
    if with_waitress:
        fake = types.ModuleType("waitress")
        fake.serve = lambda app, **kw: calls.append(("waitress", kw))
        sys.modules["waitress"] = fake
    else:
        sys.modules.pop("waitress", None)
        sys.modules["waitress"] = None      # import raises ImportError
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            code = cli._serve(args)
    finally:
        for name, saved in (("mentar.web.app", saved_web), ("waitress", saved_waitress)):
            if saved is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved
    return code, buf.getvalue(), calls


def test_default_serves_only_this_computer():
    """The invariant is the BIND ADDRESS, not which server implements it.

    This used to pin `("flask", ...)`. That encoded an implementation choice, so
    it failed when the default moved to waitress even though the thing actually
    worth protecting -- loopback only -- was still true. Assert the guarantee.
    """
    code, out, calls = _run(_Args())
    assert code == 0
    assert len(calls) == 1, calls
    server, kwargs = calls[0]
    assert server in ("waitress", "flask"), calls
    assert kwargs["host"] == "127.0.0.1", "the default must never leave this computer"
    assert kwargs["port"] == 5000
    assert "127.0.0.1:5000" in out
    assert "Only THIS computer" in out
    # and it points at the advanced path without doing it
    assert "--lan" in out


def test_default_prefers_waitress_so_no_dev_server_warning_reaches_a_parent():
    """2026-08-15, found by running the packaged binary rather than reading code:
    Flask's server prints "WARNING: This is a development server..." in bold red
    directly under Mentar's own calm banner. werkzeug hardcodes it -- there is no
    suppress flag -- so the fix is to use the server we already ship."""
    code, _out, calls = _run(_Args())
    assert code == 0
    assert calls[0][0] == "waitress", calls
    assert calls[0][1]["host"] == "127.0.0.1", "still loopback -- waitress is not --lan"


def test_default_still_runs_when_waitress_is_missing():
    """A bare `pip install flask` must not lose the ability to run at all. The dev
    server stays as the fallback; its warning is then at least accurate."""
    code, out, calls = _run(_Args(), with_waitress=False)
    assert code == 0, out
    assert calls == [("flask", {"host": "127.0.0.1", "port": 5000, "debug": False})], calls
    assert "Only THIS computer" in out


def test_lan_mode_states_what_it_exposes_before_serving():
    code, out, calls = _run(_Args(lan=True))
    assert code == 0
    armed = [c for c in calls if c[0] == "set_lan_mode"]
    assert armed == [("set_lan_mode", {"enabled": True, "expose_admin": False})], calls
    served = [c for c in calls if c[0] == "waitress"]
    assert served and served[0][1]["host"] == "0.0.0.0", calls
    # What a parent has to know, in the output rather than in a doc: it is still
    # local, and the grown-up pages did NOT go to the network (2026-08-15 — the
    # guard means the honest message changed from "beware" to "these stay here").
    assert "entirely local" in out.lower(), out
    assert "PARENT VIEW" in out and "stay on" in out, out
    assert "--expose-admin" in out, "the opt-out must be discoverable"


def test_expose_admin_says_plainly_what_it_gives_away():
    """Opting out of the boundary has to be blunter than opting in, not quieter."""
    from mentar import parent_pin

    real = parent_pin.has_pin
    parent_pin.has_pin = lambda: True  # without one it refuses to start at all
    try:
        code, out, calls = _run(_Args(lan=True, expose_admin=True))
    finally:
        parent_pin.has_pin = real
    assert code == 0
    assert ("set_lan_mode", {"enabled": True, "expose_admin": True}) in calls, calls
    low = out.lower()
    assert "no password" in low, out
    assert "parent pin" in low, out
    assert "transcripts" in low, out
    assert "parent view" in low, out


def test_lan_mode_fails_clearly_without_a_real_server():
    """Flask's own server must never be the thing exposed to a network, so a
    missing waitress is an error with an install line -- not a silent fallback."""
    code, out, calls = _run(_Args(lan=True), with_waitress=False)
    assert code == 1
    assert not calls, "nothing may be served without a production server"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ✓ {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} serve-mode tests passed.")


# ── Bind failures (2026-08-15) ───────────────────────────────────────────────
# The likeliest real-world cause is Mentar already running: someone double-clicked
# the binary twice, or closed the window without stopping it. waitress raises a bare
# OSError and prints a traceback, which reads as a crash to a parent.

def test_port_in_use_explains_instead_of_traceback(capsys):
    import errno

    import mentar.cli.__main__ as cli

    def boom():
        raise OSError(errno.EADDRINUSE, "Address already in use")

    code = cli._serve_or_explain(boom, 5000, "this computer")
    err = capsys.readouterr().err
    assert code == 1
    assert "already using port 5000" in err
    assert "http://127.0.0.1:5000" in err, "tell them where it probably already is"
    assert "--port 5001" in err, "and give them a way out"
    assert "Traceback" not in err


def test_windows_bind_error_code_is_handled_too():
    """Windows uses WSAEADDRINUSE (10048), not errno 98 -- and Windows is the
    platform the binary most targets."""
    import mentar.cli.__main__ as cli

    def boom():
        raise OSError(10048, "Only one usage of each socket address is permitted")

    assert cli._serve_or_explain(boom, 5000, "this computer") == 1


def test_unexpected_oserror_is_not_swallowed():
    """A disk or permission error must still surface -- this handler is for ONE
    diagnosis, not a blanket except."""
    import mentar.cli.__main__ as cli

    def boom():
        raise OSError(13, "Permission denied")

    with pytest.raises(OSError):
        cli._serve_or_explain(boom, 5000, "this computer")


def test_ctrl_c_is_a_clean_stop_not_a_crash(capsys):
    import mentar.cli.__main__ as cli

    def boom():
        raise KeyboardInterrupt

    assert cli._serve_or_explain(boom, 5000, "this computer") == 0
    assert "Stopped." in capsys.readouterr().out
