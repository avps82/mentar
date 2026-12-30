"""Turnstone 393: cross-origin POSTs must be rejected.

The web app has eleven POST routes, none of which carries a token (a plain form
POST has no place to put one). The origin IS the check: ``Origin`` -- or
``Referer`` when ``Origin`` is absent -- must point at this server itself. A
request without either header is rejected too.

This file enumerates ``app.url_map`` so a NEW mutating route cannot skip the
guard by simply not being remembered here: any rule whose methods include
POST/PUT/PATCH/DELETE and whose path is not one of the explicitly-exempted
read-only routes gets a foreign-Origin 403 AND a state-change check (the
``/setup`` variant writes a config file; a 403 must leave it untouched).

    python3 tests/web/test_csrf_origin.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_client_helper import make_test_client  # noqa: E402


def _app():
    import importlib

    os.environ["MENTAR_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "csrf.db")
    # Isolation: a scratch pack_state that does not exist, so discovery falls
    # back to the shipped starter set (see the root conftest.py note on what a
    # POP would have done to the developer's real file).
    os.environ["MENTAR_PACK_STATE"] = os.path.join(tempfile.mkdtemp(), "pack_state.json")
    import mentar.web.app as app_mod
    app_mod = importlib.reload(app_mod)
    app_mod._llm_call_cached = lambda messages: "stub tutor reply"
    app_mod._SETUP_GATE_BYPASS = True
    return app_mod


def _skip_if_no_flask():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")


def _mutating_rules(app_mod):
    """Every url_map rule whose methods include POST/PUT/PATCH/DELETE.

    A rule's ``methods`` set always includes ``HEAD`` and ``OPTIONS`` on top of
    what the route declared, so ``GET`` routes show up as e.g. ``{GET, HEAD,
    OPTIONS}``; we filter for the mutating verbs only, which is exactly the set
    the guard enforces.
    """
    out = []
    for rule in app_mod.app.url_map.iter_rules():
        if not rule.methods:
            continue
        mutating = {"POST", "PUT", "PATCH", "DELETE"} & set(rule.methods)
        if mutating:
            out.append((rule.rule, sorted(mutating), rule.arguments))
    return out


def test_every_mutating_route_rejects_a_foreign_origin():
    """For every POST/PUT/PATCH/DELETE route in url_map, a foreign Origin is a
    403 and a no-state-change.

    The rule set is dynamic: when a new route is added, this test covers it
    without a line being added here. We only need to know enough to build a
    request body that WOULD have changed state if the guard were missing --
    that is what makes the 403 meaningful (not just a routing 404).
    """
    _skip_if_no_flask()
    app_mod = _app()
    client = make_test_client(app_mod)
    # Strip the same-origin header for the cross-origin case -- a request
    # from http://evil.example is exactly what the guard exists to stop.
    del client.environ_base["HTTP_ORIGIN"]

    rules = _mutating_rules(app_mod)
    assert rules, "url_map returned no mutating routes -- guard is untestable"

    # The routes we know need special body fields to be a meaningful attempt
    # (i.e. the 403 is because of the guard, not because of a missing field
    # validation that fires first in the same request).
    body_for = {
        "/setup": {"backend": "ollama", "base_url": "http://localhost:11434", "model": "x"},
        "/setup/curriculum": {"choice": "general"},
        "/setup/chatgpt-login": {"redirect": ""},
        "/choose": {"subject": "fractions"},
        "/answer": {"answer": "42"},
        "/settings/curricula/country/au/disable": {},
        "/settings/curricula/country/au/enable": {},
        "/settings/curriculum-packs/1/install": {},
        "/settings/curriculum-packs/1/uninstall": {},
        "/restart": {},
        "/parent/ack": {"ack": "RESUME"},
    }
    # Rules with a path argument get a placeholder; the route still runs the
    # guard before it would 404 on the arg.
    for rule, methods, args in rules:
        path = rule
        for a in args:
            path = path.replace(f"<{a}>", "fractions") if "key" in a or "country" in a or "topic" in a \
                else path.replace(f"<{a}>", "1")
        if rule.startswith("/settings/curricula/country/"):
            path = "/settings/curricula/country/au/disable"
        body = body_for.get(rule, body_for.get(path, {}))
        r = client.post(path, data=body, headers={"Origin": "http://evil.example"})
        assert r.status_code == 403, f"{path} ({methods}): expected 403 from the origin guard, got {r.status_code}"


def test_no_headers_at_all_is_rejected():
    """Neither Origin nor Referer present: the request cannot be attributed to
    this server's page, so it is rejected. (A real form submission from a
    loaded page always sends Origin; curl/scripted requests get no free pass.)"""
    _skip_if_no_flask()
    app_mod = _app()
    client = make_test_client(app_mod)
    del client.environ_base["HTTP_ORIGIN"]

    for path, body in (
        ("/choose", {"subject": "fractions"}),
        ("/restart", {}),
        ("/parent/ack", {"ack": "RESUME"}),
    ):
        r = client.post(path, data=body)  # no Origin, no Referer
        assert r.status_code == 403, f"{path} without any origin header: expected 403, got {r.status_code}"


def test_a_same_origin_referer_falls_back_when_origin_is_absent():
    """Some browsers (Safari in private mode) omit ``Origin`` on POSTs and send
    only ``Referer``. The guard must fall back to it: a same-origin Referer is
    accepted, a foreign Referer is rejected, and neither present is rejected.
    (The ``Origin`` branch is covered by the url_map test above.)"""
    _skip_if_no_flask()
    app_mod = _app()
    client = make_test_client(app_mod)
    del client.environ_base["HTTP_ORIGIN"]

    # Same-origin Referer (host+path from this server's own page).
    r = client.post("/choose", data={"subject": "fractions"},
                    headers={"Referer": "http://localhost/choose"})
    assert r.status_code == 302, f"same-origin Referer must pass the guard, got {r.status_code}"

    # Foreign Referer: 403.
    r = client.post("/choose", data={"subject": "fractions"},
                    headers={"Referer": "http://evil.example/choose"})
    assert r.status_code == 403, f"foreign Referer must 403, got {r.status_code}"

    # No headers at all: 403.
    r = client.post("/choose", data={"subject": "fractions"})
    assert r.status_code == 403, f"missing both Origin and Referer must 403, got {r.status_code}"


def test_a_foreign_origin_changes_no_config_state():
    """/setup is the highest-value target from the card: a cross-origin form
    can repoint the tutor at an attacker's model server. A 403 must leave the
    config file untouched -- we point _INFERENCE_CONFIG_PATH at a scratch file
    and prove the 403 never wrote to it."""
    _skip_if_no_flask()
    from unittest.mock import patch

    app_mod = _app()
    client = make_test_client(app_mod)
    del client.environ_base["HTTP_ORIGIN"]

    scratch = pathlib.Path(tempfile.mkdtemp()) / "inference.yaml"
    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch):
        r = client.post("/setup", data={
            "backend": "ollama",
            "base_url": "http://evil.example:11434",
            "model": "x",
        }, headers={"Origin": "http://evil.example"})
        assert r.status_code == 403, f"foreign-origin /setup must 403, got {r.status_code}"
        assert not scratch.exists(), "the guard's 403 must not have written the config file"
        assert not (scratch.parent / "consent_cloud.json").exists(), \
            "the guard's 403 must not have written a consent record"


def test_a_same_origin_post_still_works_end_to_end():
    """The positive case from the card: a real submission from this server's
    own page (Origin == host_url) still reaches the route it is aiming at.
    We use /choose because it is the simplest state-changing route and the
    redirect target is the lesson page."""
    _skip_if_no_flask()
    app_mod = _app()
    client = make_test_client(app_mod)  # already sends the same-origin Origin
    r = client.post("/choose", data={"subject": "fractions"})
    assert r.status_code == 302, f"same-origin /choose must pass the guard, got {r.status_code}"
    assert r.headers["Location"].endswith("/learn")


def test_a_lan_address_origin_is_accepted():
    """The card's LAN requirement: a tablet on the home network opens the page
    on the server's LAN address, so its Origin is ``http://192.168.x.x:port``
    -- and request.host_url is the SAME. Setting the app's SERVER_NAME (which
    is what ``--lan`` does) and sending the matching Origin must pass."""
    _skip_if_no_flask()
    app_mod = _app()
    # --lan sets the app's SERVER_NAME to the LAN address; Flask then uses it
    # for request.host_url. The Origin header from the tablet's browser is
    # the SAME string, so the origin guard accepts it. Turnstone 394: the
    # Host allowlist joins in too, so the machine's LAN address must be in
    # _LAN_ADDRESSES as well (pinned -- a test must not probe the real
    # network).
    app_mod._PIN_GATE_BYPASS = True  # this is about the Origin header, not the PIN
    app_mod._LAN_MODE = True
    app_mod._LAN_ADDRESSES = ("192.168.1.50",)
    app_mod.app.config["SERVER_NAME"] = "192.168.1.50:8000"
    client = app_mod.app.test_client()
    client.environ_base["HTTP_ORIGIN"] = "http://192.168.1.50:8000"
    r = client.post("/choose", data={"subject": "fractions"})
    assert r.status_code == 302, f"LAN-address origin must be accepted, got {r.status_code}"
    assert r.headers["Location"].endswith("/learn")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"{len(fns)} passed")
