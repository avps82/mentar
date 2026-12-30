"""Shared Flask test client for the web suite.

Every route that mutates state is origin-checked (Turnstone 393): a
POST/PUT/PATCH/DELETE without this server's own Origin (or, when Origin is
absent, Referer) is a 403. A real browser always sends one of the two when a
form is submitted from a loaded page, so the client must send one too -- and
it must send the SAME one the app will see as its own origin, i.e.
``request.host_url``.

Sending it once, here, is the point: adding it to every test would be the kind
of copy-paste that quietly drops the header somewhere and the suite goes red on
a machine where nothing changed. New web tests build their client through
``make_test_client()`` and inherit the header.

The Flask test client's default server name is "localhost", so the origin is
"http://localhost" (scheme http, no port). That is the origin the guard
compares against, so the header is built from a test request context, not from
a hardcoded string: a test that overrides SERVER_NAME (e.g. for a LAN-address
case) gets a matching origin automatically.
"""

from __future__ import annotations

import sys
from pathlib import Path

# The web test files import this from the same directory (tests/web/), both
# under pytest (root conftest adds src/) and under their standalone
# `python3 tests/web/test_x.py` smoke runners, which insert only src/ on
# sys.path -- so put THIS file's directory there too, once.
sys.path.insert(0, str(Path(__file__).resolve().parent))


def make_test_client(app_mod=None, *, bypass_setup_gate: bool = True,
                     bypass_pin_gate: bool = True):
    """A fresh test_client whose mutating requests carry this server's own
    Origin header, the way a real submission from a loaded Mentar page does.

    ``app_mod`` is the (already reloaded) mentar.web.app module the client
    should wrap; when omitted it is imported fresh. Callers that reload the
    module for isolation must pass the reloaded object.

    ``bypass_setup_gate`` mirrors what every pre-393 test helper did: set the
    R9 bypass so tests are not slowed or flaked out by a live reachability
    probe. Pass ``False`` for a test file that is testing the gate itself
    (test_setup_gate.py) -- the Origin header still applies, so same-origin
    POSTs reach the gate they are trying to exercise.
    """
    if app_mod is None:
        import importlib

        import mentar.web.app as app_mod
        app_mod = importlib.reload(app_mod)
    app_mod._llm_call_cached = lambda messages: "stub tutor reply"
    app_mod._SETUP_GATE_BYPASS = bypass_setup_gate
    app_mod._PIN_GATE_BYPASS = bypass_pin_gate  # test_parent_pin_gate.py turns it on

    c = app_mod.app.test_client()
    origin = app_mod.app.test_request_context("/").request.host_url.rstrip("/")
    c.environ_base["HTTP_ORIGIN"] = origin
    return c
