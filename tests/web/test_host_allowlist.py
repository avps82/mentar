"""Turnstone 394: the app must serve only its own addresses (Host allowlist).

393's Origin/Referer check is bypassed by DNS rebinding: a hostile page
makes the browser resolve an attacker domain to this server's IP, so to the
browser Mentar IS the attacker's origin -- and GET /parent (a child's
transcripts and escalation alerts) comes back 200 to the hostile page. The
one thing a rebinding page cannot forge is the ``Host`` header: it still
carries the attacker domain. So the app serves only its own addresses:

    localhost / 127.0.0.1 / [::1], any port  (always)
    the machine's own hostname (+ .local) and any IP literal  (under --lan only)

Anything else is a 400, on GET and POST alike. The session cookie is also
SameSite=Lax, so a cross-site request cannot ride the family's session even
before the guards see it.

    python3 tests/web/test_host_allowlist.py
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

    os.environ["MENTAR_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "host.db")
    # Isolation: a scratch pack_state that does not exist, so discovery falls
    # back to the shipped starter set (see the root conftest.py note on what a
    # POP would have done to the developer's real file).
    os.environ["MENTAR_PACK_STATE"] = os.path.join(tempfile.mkdtemp(), "pack_state.json")
    import mentar.web.app as app_mod
    app_mod = importlib.reload(app_mod)
    app_mod._llm_call_cached = lambda messages: "stub tutor reply"
    app_mod._SETUP_GATE_BYPASS = True
    # A test must never let the machine's real network decide its allowlist,
    # so pin the cache to nothing until a test opts in.
    app_mod._LAN_ADDRESSES = ()
    # set_lan_mode normally probes the machine's real addresses first; pin it
    # to a pure state flip so tests stay hermetic and fast.
    app_mod._set_lan_addresses = lambda: ()
    return app_mod


def _skip_if_no_flask():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")


def test_a_foreign_host_gets_400_on_get_and_post():
    """The card's reproduction: GET /parent with an attacker Host must be a
    400 (before this it was a 200 with the transcripts), and a POST with the
    same Host is a 400 too -- not a 302 into the setup flow."""
    _skip_if_no_flask()
    app_mod = _app()
    client = make_test_client(app_mod)
    del client.environ_base["HTTP_ORIGIN"]  # a rebinding page has no origin

    r = client.get("/parent", headers={"Host": "rebind.evil.example:5000"})
    assert r.status_code == 400, f"foreign-Host GET /parent must 400, got {r.status_code}"
    assert b"only answers to its own addresses" in r.data

    r = client.post("/parent/ack", data={"ack": "RESUME"},
                    headers={"Host": "rebind.evil.example:5000"})
    assert r.status_code == 400, f"foreign-Host POST must 400, got {r.status_code}"


def test_a_plain_foreign_host_is_rejected_without_a_port():
    _skip_if_no_flask()
    app_mod = _app()
    client = make_test_client(app_mod)
    r = client.get("/parent", headers={"Host": "evil.example"})
    assert r.status_code == 400, f"plain foreign Host must 400, got {r.status_code}"


def test_loopback_hosts_are_served_on_any_port():
    """localhost / 127.0.0.1 / [::1] with ANY port: the family's own machine
    opening the app (e.g. after a port change) must keep working. The IPv6
    literal arrives bracketed, with and without a port."""
    _skip_if_no_flask()
    app_mod = _app()
    client = make_test_client(app_mod)
    for host in ("localhost", "localhost:8000", "127.0.0.1", "127.0.0.1:5000",
                 "[::1]", "[::1]:5000"):
        r = client.get("/parent", headers={"Host": host})
        assert r.status_code != 400, f"loopback Host {host!r} must not 400, got {r.status_code}"


def test_a_lan_address_is_accepted_only_under_lan_mode():
    """--lan: the machine's own LAN address joins the allowlist, so a tablet
    opening the page on it keeps working; without --lan the same address is a
    foreign Host and 400s."""
    _skip_if_no_flask()
    app_mod = _app()
    app_mod._LAN_ADDRESSES = ("192.168.1.50", "lanhost.example")
    client = make_test_client(app_mod)

    r = client.get("/parent", headers={"Host": "192.168.1.50:8000"})
    assert r.status_code == 400, \
        f"LAN address must 400 WITHOUT --lan, got {r.status_code}"

    app_mod.set_lan_mode(True)
    app_mod._LAN_ADDRESSES = ("192.168.1.50", "lanhost.example")
    r = client.get("/parent", headers={"Host": "192.168.1.50:8000"})
    assert r.status_code != 400, \
        f"LAN address must be served under --lan, got {r.status_code}"
    r = client.get("/parent", headers={"Host": "lanhost.example"})
    assert r.status_code != 400, \
        f"LAN hostname must be served under --lan, got {r.status_code}"

    # A DOMAIN NAME that is not this machine's own is refused even under --lan:
    # that is the DNS-rebinding shape (an attacker's name resolving to us).
    r = client.get("/parent", headers={"Host": "rebind.evil.example:8000"})
    assert r.status_code == 400, \
        f"a foreign domain name must 400 even under --lan, got {r.status_code}"


def test_an_ip_literal_host_is_served_under_lan_mode_whatever_the_address():
    """The real-machine regression found in review: the dev box's LAN address was
    192.168.1.124 but the discovery function returned only 127.0.1.1 + the hostname,
    so a tablet on http://192.168.1.124:5000 would have been refused. IP literals
    cannot be a rebinding Host (rebinding needs a NAME), so under --lan they are
    served -- IPv4 and IPv6 -- and WITHOUT --lan they are not (only loopback is)."""
    _skip_if_no_flask()
    app_mod = _app()
    client = make_test_client(app_mod)
    hosts = ("192.168.1.124:5000", "100.98.206.22:5000", "[fd7a:115c:a1e0::8b29:ce17]:5000")
    for host in hosts:
        r = client.get("/parent", headers={"Host": host})
        assert r.status_code == 400, f"{host} must 400 WITHOUT --lan, got {r.status_code}"
    app_mod.set_lan_mode(True)
    for host in hosts:
        r = client.get("/parent", headers={"Host": host})
        assert r.status_code != 400, f"{host} must be served under --lan, got {r.status_code}"
    # an IP-looking NAME is still a name: not an address, so not allowed
    r = client.get("/parent", headers={"Host": "192.168.1.124.evil.example:5000"})
    assert r.status_code == 400


def test_own_names_are_the_hostname_and_its_dot_local_form():
    """--lan names: an iPad finds the machine as <hostname>.local over mDNS."""
    _skip_if_no_flask()
    from unittest.mock import patch

    app_mod = _app()
    with patch.object(app_mod.socket, "gethostname", lambda: "Gaming-PC"), \
         patch.object(app_mod.socket, "getfqdn", lambda: "Gaming-PC.localdomain"):
        names = app_mod._own_lan_addresses()
    assert {"gaming-pc", "gaming-pc.local", "gaming-pc.localdomain"} <= names, names
    # never loopback aliases, and no IP address is ever invented
    assert "localhost" not in names and not any(n[0].isdigit() for n in names)


def test_the_session_cookie_carries_samesite_lax():
    _skip_if_no_flask()
    app_mod = _app()
    assert app_mod.app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    client = make_test_client(app_mod)
    r = client.get("/setup")
    set_cookie = r.headers.get("Set-Cookie", "")
    if set_cookie:  # a login flow may not set one on every response
        assert "SameSite=Lax" in set_cookie, \
            f"session cookie must carry SameSite=Lax, got: {set_cookie}"


def test_mutation_removing_the_host_check_makes_the_rebinding_get_pass():
    """The card's mutation check, made self-contained: with the allowlist
    helper forced to accept everything, the original reproduction (foreign-Host
    GET /parent) stops 400ing -- proof the 400 comes from THIS check and not
    from some unrelated guard. (Deleting the guard in app.py would do the
    same; this needs no edit to the code under test.)"""
    _skip_if_no_flask()
    from unittest.mock import patch

    app_mod = _app()
    client = make_test_client(app_mod)
    del client.environ_base["HTTP_ORIGIN"]
    with patch.object(app_mod, "_host_is_own", lambda req: True):
        r = client.get("/parent", headers={"Host": "rebind.evil.example:5000"})
        assert r.status_code != 400, \
            "with the check disabled the rebinding GET passes -- so the " \
            f"enabled check is what produced the 400 (got {r.status_code} here)"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"{len(fns)} passed")
