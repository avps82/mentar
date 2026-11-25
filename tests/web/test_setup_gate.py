"""Tests for R9 -- the first-run setup gate (/setup) and live config reload.

Deliberately does NOT set _SETUP_GATE_BYPASS -- these tests exist specifically
to prove the gate itself works, unlike every other web test which bypasses it.

    python3 tests/web/test_setup_gate.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time
from unittest.mock import MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
# Turnstone 393: mutating requests are origin-checked, so the shared helper
# sends this server's own Origin. These tests prove the R9 gate, so the setup
# gate bypass stays OFF (bypass_setup_gate=False).
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_client_helper import make_test_client  # noqa: E402


def _client():
    """Fresh (app_mod, test_client) pair, gate NOT bypassed -- each test
    patches app_mod._INFERENCE_CONFIG_PATH to its own scratch location so
    nothing ever touches the real repo's config/inference.yaml."""
    os.environ["MENTAR_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test_setup_gate.db")
    # Isolation: a scratch path that does not exist, so the app falls back to
    # the shipped starter set. This line used to POP the variable, which resolved
    # the DEFAULT path -- the developer's real curriculum/pack_state.json. See the
    # note in the root conftest.py for what that cost.
    os.environ["MENTAR_PACK_STATE"] = os.path.join(tempfile.mkdtemp(), "pack_state.json")
    import importlib

    import mentar.web.app as app_mod
    app_mod = importlib.reload(app_mod)
    # No _llm_call_cached stub and NO _SETUP_GATE_BYPASS: these tests exist to
    # prove the gate works. The Origin header (same-origin) still applies, so
    # POSTs reach the gate rather than being 403'd before it.
    return app_mod, make_test_client(app_mod, bypass_setup_gate=False)


def _reachable_openai_mock():
    mock_client = MagicMock()
    mock_client.models.list.return_value = []
    return mock_client


def test_gate_redirects_to_setup_when_config_missing():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch = pathlib.Path(tempfile.mkdtemp()) / "inference.yaml"  # never created
    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch):
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["Location"].endswith("/setup")


def test_gate_redirects_to_setup_when_backend_unreachable():
    """Config file EXISTS but the backend fails the reachability probe --
    must still gate (the maintainer's explicit call: missing OR not working)."""
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"
    scratch_cfg.write_text("backend: vllm\nvllm:\n  base_url: http://x/v1\n  model: m\n", encoding="utf-8")

    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg):
        app_mod._LLM_STATUS_ENDPOINT = {"base_url": "http://x/v1", "api_key": "no-key", "model": "m"}
        app_mod._SETUP_GATE_CACHE["ok"] = None
        app_mod._SETUP_GATE_CACHE["checked_at"] = 0.0
        with patch("openai.OpenAI", side_effect=ConnectionError("refused")):
            r = c.get("/", follow_redirects=False)
            assert r.status_code == 302
            assert r.headers["Location"].endswith("/setup")


def test_gate_allows_through_when_backend_reachable():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"
    scratch_cfg.write_text("backend: vllm\nvllm:\n  base_url: http://x/v1\n  model: m\n", encoding="utf-8")

    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg):
        app_mod._LLM_STATUS_ENDPOINT = {"base_url": "http://x/v1", "api_key": "no-key", "model": "m"}
        app_mod._SETUP_GATE_CACHE["ok"] = None
        app_mod._SETUP_GATE_CACHE["checked_at"] = 0.0
        with patch("openai.OpenAI", return_value=_reachable_openai_mock()):
            r = c.get("/", follow_redirects=False)
            assert r.status_code == 200


def test_gate_allows_in_process_backend_without_probing():
    """An in-process llamacpp backend has no HTTP endpoint -- its mere
    presence (config file exists, _LLM_STATUS_ENDPOINT is None) counts as
    configured, never probed, never gated."""
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"
    scratch_cfg.write_text("backend: llamacpp\nllamacpp:\n  mode: in_process\n", encoding="utf-8")

    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg):
        app_mod._LLM_STATUS_ENDPOINT = None
        app_mod._SETUP_GATE_CACHE["ok"] = None
        app_mod._SETUP_GATE_CACHE["checked_at"] = 0.0
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 200


def test_setup_page_itself_is_never_gated():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch = pathlib.Path(tempfile.mkdtemp()) / "inference.yaml"  # missing -> gate would trigger
    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch):
        r = c.get("/setup")
        assert r.status_code == 200
        assert "Let's connect Mentar" in r.get_data(as_text=True)


def test_setup_save_writes_local_config_and_reloads_without_restart():
    """The key claim: an EXISTING controller (built before setup) picks up
    the new backend on its NEXT call, with no process restart -- because
    _llm_call is a stable indirection, not a snapshot."""
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"  # does not exist yet
    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg):
        with patch("openai.OpenAI", return_value=_reachable_openai_mock()):
            r = c.post("/setup", data={
                "backend": "ollama", "base_url": "http://localhost:11434/v1", "model": "gemma2:9b",
            }, follow_redirects=False)
        assert r.status_code == 302
        # First run (nothing beyond the shipped starter packs is on) lands on
        # the curriculum picker, not the home page: without it a family who has
        # just configured a model opens on simple arithmetic whatever year their
        # child is in. The 'already chosen' branch is covered below.
        assert r.headers["Location"].endswith("/setup/curriculum")
        assert scratch_cfg.exists()
        written = scratch_cfg.read_text(encoding="utf-8")
        assert "backend: ollama" in written
        assert "gemma2:9b" in written

        # Reload actually happened -- no restart, just re-reading the file.
        assert app_mod._INFERENCE_CFG["backend"] == "ollama"
        assert app_mod._llm_call_cached is None  # reset, will rebuild from NEW config on next call


def test_llm_call_reflects_new_backend_immediately_no_restart():
    """The actual end-to-end claim: _llm_call (the SAME function object every
    already-constructed SessionController holds a reference to, wrapped in
    controller._make_safe_llm) picks up a config change on its very next
    invocation -- proven by swapping what make_llm_call returns between two
    calls to the SAME _llm_call function, no module reload in between."""
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()  # noqa: F841
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"

    def _fake_make_llm_call(cfg):
        model = cfg.get(cfg.get("backend"), {}).get("model", "?")
        return lambda messages: f"response-from-{model}"

    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg), \
         patch.object(app_mod, "make_llm_call", side_effect=_fake_make_llm_call):
        with patch("openai.OpenAI", return_value=_reachable_openai_mock()):
            c.post("/setup", data={
                "backend": "ollama", "base_url": "http://localhost:11434/v1", "model": "model-one",
            })
        first = app_mod._llm_call([{"role": "user", "content": "hi"}])
        assert first == "response-from-model-one"

        with patch("openai.OpenAI", return_value=_reachable_openai_mock()):
            c.post("/setup", data={
                "backend": "ollama", "base_url": "http://localhost:11434/v1", "model": "model-two",
            })
        # SAME _llm_call function object, SAME test, no reload/restart --
        # yet it now answers with the new model.
        second = app_mod._llm_call([{"role": "user", "content": "hi"}])
        assert second == "response-from-model-two"


def test_setup_save_never_inlines_api_key_writes_to_dotenv_instead():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"
    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg):
        with patch("openai.OpenAI", return_value=_reachable_openai_mock()):
            c.post("/setup", data={
                "backend": "vllm", "base_url": "http://192.168.1.10:4000/v1",
                "model": "gemma2:9b", "api_key": "FAKE-KEY-1",
            })

        written_yaml = scratch_cfg.read_text(encoding="utf-8")
        assert "FAKE-KEY-1" not in written_yaml
        assert "${MENTAR_VLLM_API_KEY}" in written_yaml

        dotenv = (scratch_dir / ".env").read_text(encoding="utf-8")
        assert "FAKE-KEY-1" in dotenv
        assert "MENTAR_VLLM_API_KEY" in dotenv


def test_setup_save_blank_api_key_uses_no_key_default():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"
    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg):
        with patch("openai.OpenAI", return_value=_reachable_openai_mock()):
            c.post("/setup", data={
                "backend": "vllm", "base_url": "http://x/v1", "model": "m", "api_key": "",
            })
        written = scratch_cfg.read_text(encoding="utf-8")
        assert "no-key" in written
        assert not (scratch_dir / ".env").exists()


def test_setup_save_shows_error_and_does_not_redirect_when_unreachable():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"
    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg):
        with patch("openai.OpenAI", side_effect=ConnectionError("refused")):
            r = c.post("/setup", data={
                "backend": "vllm", "base_url": "http://unreachable/v1", "model": "m",
            })
        assert r.status_code == 200  # stays on the setup page, no redirect
        assert "couldn" in r.get_data(as_text=True).lower()
        # Config IS written even though unreachable -- the parent can fix
        # connectivity later without re-typing everything.
        assert scratch_cfg.exists()


def test_setup_save_rejects_missing_fields():
    try:
        import flask  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("flask not installed (web extra)")

    app_mod, c = _client()
    scratch_dir = pathlib.Path(tempfile.mkdtemp())
    scratch_cfg = scratch_dir / "inference.yaml"
    with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch_cfg):
        r = c.post("/setup", data={"backend": "vllm", "base_url": "", "model": ""})
        assert r.status_code == 200
        assert "fill in all fields" in r.get_data(as_text=True).lower()
        assert not scratch_cfg.exists()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ✓ {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} setup-gate tests passed.")


# ── Cloud backends (P2): consent-gated /setup Option C ────────────────────────

def _cloud_form(**over):
    base = {"backend": "openai", "model": "gpt-5.2-mini", "api_key": "sk-test",
            "cloud_ack": "on", "cloud_confirm": "AGREE"}
    base.update(over)
    return base


def test_cloud_save_without_consent_writes_nothing(monkeypatch):
    """Missing checkbox OR missing/wrong typed word: the form errors and NOT ONE
    file is written — no yaml, no .env, no consent record. consent_path is
    patched INTO the tmpdir so an early-record bug cannot hide by writing to
    the repo's real config dir instead."""
    import mentar.consent as C
    app_mod, client = _client()
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"
        monkeypatch.setattr(C, "consent_path",
                            lambda: pathlib.Path(td) / "cloud_consent.yaml")
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg), \
             patch.object(app_mod, "_probe_llm_backend", return_value=(True, 5, None)):
            for broken in (_cloud_form(cloud_ack=""), _cloud_form(cloud_confirm="yes"),
                           _cloud_form(cloud_confirm="")):
                r = client.post("/setup", data=broken)
                assert r.status_code == 200
                assert b"AGREE" in r.data          # the error names the fix
                assert not cfg.exists()
                assert not (pathlib.Path(td) / ".env").exists()
        assert not (pathlib.Path(td) / "cloud_consent.yaml").exists()


def test_cloud_save_with_consent_records_and_reloads(monkeypatch):
    import mentar.consent as C
    app_mod, client = _client()
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"
        consent = pathlib.Path(td) / "cloud_consent.yaml"
        monkeypatch.setattr(C, "consent_path", lambda: consent)
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg), \
             patch.object(app_mod, "_probe_llm_backend", return_value=(True, 5, None)):
            r = client.post("/setup", data=_cloud_form())
            assert r.status_code == 302, r.data[:300]
            # yaml holds the ${VAR} reference, never the literal key
            text = cfg.read_text()
            assert "${OPENAI_API_KEY}" in text and "sk-test" not in text
            env = (pathlib.Path(td) / ".env").read_text()
            assert 'OPENAI_API_KEY="sk-test"' in env
            assert C.has_cloud_consent("openai", path=consent)


def test_cloud_config_without_consent_record_fails_the_gate(monkeypatch):
    """A hand-placed cloud yaml (or a wiped consent file) must send every route
    back to /setup — make_llm_call would refuse it, so the gate saying 'ready'
    would bounce the child into a broken session."""
    import mentar.consent as C
    app_mod, client = _client()
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"
        cfg.write_text(
            'backend: claude\nclaude:\n  model: "m"\n  api_key: "k"\n', encoding="utf-8")
        monkeypatch.setattr(C, "consent_path", lambda: pathlib.Path(td) / "absent.yaml")
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg):
            app_mod._reload_inference_config()
            r = client.get("/", follow_redirects=False)
            assert r.status_code == 302 and "/setup" in r.headers["Location"]


def test_setup_page_discloses_what_leaves_the_device():
    """The SAFETY §4.5 wording is load-bearing: what leaves, to whom, under
    whose account, that the local promise is suspended, and how to turn it off."""
    app_mod, client = _client()
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"
        cfg.write_text("backend: ollama\nollama: {model: m}\n", encoding="utf-8")
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg):
            html = client.get("/setup").data.decode()
    for phrase in ("sent\n    over the internet", "under <em>your</em> account",
                   "data operator", "does not fully apply", "turn it off"):
        assert phrase.replace("\n    ", " ") in html.replace("\n    ", " "), phrase


def test_trust_strip_tells_the_truth_about_cloud(monkeypatch):
    import mentar.consent as C
    app_mod, client = _client()
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"
        consent = pathlib.Path(td) / "cloud_consent.yaml"
        # local config: the absolute wording stays
        cfg.write_text("backend: ollama\nollama: {model: m}\n", encoding="utf-8")
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg):
            app_mod._reload_inference_config()
            html = client.get("/setup").data.decode()
            assert "no cloud · no accounts" in html
            # cloud config + consent: the strip must CHANGE
            monkeypatch.setattr(C, "consent_path", lambda: consent)
            C.record_cloud_consent("claude", path=consent)
            cfg.write_text(
                'backend: claude\nclaude:\n  model: "m"\n  api_key: "k"\n', encoding="utf-8")
            app_mod._reload_inference_config()
            html = client.get("/setup").data.decode()
            assert "no cloud · no accounts" not in html
            assert "Anthropic" in html and "parent-approved" in html


def test_trust_strip_names_the_chatgpt_backend_too(monkeypatch):
    """openai_chatgpt is in _CLOUD_BACKENDS; omitting it from the provider table
    left every page still claiming 'no cloud - no accounts' while a child's
    turns went to OpenAI (measured 2026-08-28)."""
    app_mod, _client_ = _client()
    for backend, expect in (("openai", "OpenAI"), ("claude", "Anthropic"),
                            ("openai_chatgpt", "OpenAI"), ("ollama", None)):
        app_mod._INFERENCE_CFG = {"backend": backend}
        got = app_mod._inject_cloud_state()["cloud_provider"]
        if expect is None:
            assert got is None, f"{backend} must not claim a cloud provider"
        else:
            assert got and expect in got, f"{backend} -> {got!r}"


def test_chatgpt_backend_is_not_ready_without_a_signin(monkeypatch):
    """No OpenAI-compatible endpoint exists for this backend, so the 'None means
    in-process, trust it' branch green-lit it with NO sign-in: the child started
    a session and every turn failed (measured 2026-08-28)."""
    import mentar.consent as C
    app_mod, client = _client()
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"
        cfg.write_text("backend: openai_chatgpt\nopenai_chatgpt:\n  model: m\n")
        consent = pathlib.Path(td) / "cloud_consent.yaml"
        monkeypatch.setattr(C, "consent_path", lambda: consent)
        C.record_cloud_consent("openai_chatgpt", path=consent)
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg):
            app_mod._reload_inference_config()
            # consent recorded, but no sign-in on this machine
            with patch.object(app_mod, "_chatgpt_login_status",
                              return_value={"present": False}):
                app_mod._SETUP_GATE_CACHE["ok"] = None
                assert app_mod._setup_is_complete() is False
                r = client.get("/", follow_redirects=False)
                assert r.status_code == 302 and "/setup" in r.headers["Location"]
            # with a sign-in present it becomes ready
            with patch.object(app_mod, "_chatgpt_login_status",
                              return_value={"present": True}):
                app_mod._SETUP_GATE_CACHE["ok"] = None
                assert app_mod._setup_is_complete() is True


def test_a_second_signin_click_does_not_spawn_a_doomed_listener(monkeypatch):
    """The callback port is fixed, so a second click used to bind-fail in a
    background thread and the page looked unchanged — the parent clicks again,
    and again. Reuse the running flow and say so (2026-08-28)."""
    import threading

    app_mod, client = _client()
    started = []
    release = threading.Event()

    def _slow_flow(*a, **kw):
        started.append(1)
        release.wait(timeout=5)

    monkeypatch.setattr("mentar.inference.chatgpt_login.run_login_flow", _slow_flow)
    app_mod._CHATGPT_LOGIN["thread"] = None
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"
        cfg.write_text("backend: ollama\nollama: {model: m}\n")
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg):
            first = client.post("/setup/chatgpt-login")
            assert b"opening in your browser" in first.data
            second = client.post("/setup/chatgpt-login")
            assert b"already open in your browser" in second.data
    release.set()
    assert len(started) == 1, "a second click must not start a second flow"


def test_a_failed_signin_reason_reaches_the_parent(monkeypatch):
    """Without this the panel just says 'Not signed in yet' forever, with the
    real reason buried in a log the parent will never read."""
    app_mod, client = _client()

    def _fail(*a, **kw):
        raise RuntimeError("port 1455 on this computer is already in use")

    monkeypatch.setattr("mentar.inference.chatgpt_login.run_login_flow", _fail)
    app_mod._CHATGPT_LOGIN["thread"] = None
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"
        cfg.write_text("backend: ollama\nollama: {model: m}\n")
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg):
            client.post("/setup/chatgpt-login")
            t = app_mod._CHATGPT_LOGIN["thread"]
            if t:
                t.join(timeout=5)
            html = client.get("/setup").data.decode()
    assert "Last sign-in attempt failed" in html
    assert "1455" in html


def test_the_signin_button_works_before_any_backend_is_configured(monkeypatch):
    """The first-run state IS the state the sign-in button exists for. It was
    not exempt from the setup gate, so the POST redirected to /setup and the
    button silently did nothing (2026-08-28) — found only because unrelated
    test-order pollution put the gate into its real first-run state."""
    app_mod, client = _client()
    started = []
    monkeypatch.setattr("mentar.inference.chatgpt_login.run_login_flow",
                        lambda *a, **kw: started.append(1))
    app_mod._CHATGPT_LOGIN["thread"] = None
    with tempfile.TemporaryDirectory() as td:
        # No config at all: the genuine first-run state.
        cfg = pathlib.Path(td) / "inference.yaml"
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg):
            app_mod._reload_inference_config()
            app_mod._SETUP_GATE_CACHE["ok"] = None
            assert app_mod._setup_is_complete() is False, "precondition: not set up"
            r = client.post("/setup/chatgpt-login")
            assert r.status_code == 200, "the gate must not redirect the sign-in away"
            assert b"opening in your browser" in r.data
    t = app_mod._CHATGPT_LOGIN["thread"]
    if t:
        t.join(timeout=5)
    assert started, "the flow must actually start"


# ── First-run curriculum picker (2026-08-29) ─────────────────────────────────

def test_the_picker_is_reachable_before_setup_is_complete():
    """It is part of GETTING set up, like /setup itself. Without the exemption
    the gate would redirect it away — the same bug the ChatGPT sign-in route
    had."""
    app_mod, client = _client()
    with tempfile.TemporaryDirectory() as td:
        cfg = pathlib.Path(td) / "inference.yaml"          # no config: first run
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", cfg):
            app_mod._reload_inference_config()
            app_mod._SETUP_GATE_CACHE["ok"] = None
            r = client.get("/setup/curriculum")
            assert r.status_code == 200, "the gate must not redirect the picker away"
            assert b"Which year" in r.data


def test_picking_a_year_enables_exactly_that_country_and_year():
    app_mod, client = _client()
    before = set(app_mod._ENABLED_PACKS)
    with patch.object(app_mod, "_apply_pack_change", return_value=(True, "")):
        r = client.post("/setup/curriculum",
                        data={"country": "AU", "year_level": "Year 9"})
    assert r.status_code == 302
    added = app_mod._ENABLED_PACKS - before
    assert added, "nothing was enabled"
    for key in added:
        pack = next(p for p in app_mod._all_packs_with_state() if p["key"] == key)
        assert pack["country"] == "AU" and pack["year_level"] == "Year 9", pack
    # the starter packs a family may be mid-session in are never switched OFF
    assert before <= app_mod._ENABLED_PACKS


def test_the_picker_refuses_an_empty_or_unknown_choice():
    app_mod, client = _client()
    before = set(app_mod._ENABLED_PACKS)
    for data in ({"country": "", "year_level": ""},
                 {"country": "AU", "year_level": ""},
                 {"country": "Atlantis", "year_level": "Year 9"}):
        r = client.post("/setup/curriculum", data=data)
        assert r.status_code == 200          # re-renders the form, no redirect
        assert app_mod._ENABLED_PACKS == before, f"{data} changed the pack state"


def test_the_choices_come_from_the_shipped_packs():
    """Built by discovery, so a new template adds an option with no code change."""
    app_mod, _client_ = _client()
    choices = app_mod._pack_choices()
    assert "AU" in choices, list(choices)
    assert "Year 12" in choices["AU"] and "Year 1" in choices["AU"]
    # years are grade-sorted, never lexicographic ("Year 10" < "Year 2" as strings)
    au = choices["AU"]
    assert au.index("Year 2") < au.index("Year 10"), au


def test_re_running_setup_with_packs_already_chosen_skips_the_picker():
    """The picker is a FIRST-run step. Someone changing their backend later has
    already answered it, and should land where they expected."""
    app_mod, c = _client()
    scratch = pathlib.Path(tempfile.mkdtemp()) / "inference.yaml"
    app_mod._ENABLED_PACKS.add("au_acara_year9_maths")     # beyond the starter set
    try:
        with patch.object(app_mod, "_INFERENCE_CONFIG_PATH", scratch), \
             patch("openai.OpenAI", return_value=_reachable_openai_mock()):
            r = c.post("/setup", data={
                "backend": "ollama", "base_url": "http://localhost:11434/v1",
                "model": "gemma2:9b"}, follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["Location"].endswith("/"), r.headers["Location"]
    finally:
        app_mod._ENABLED_PACKS.discard("au_acara_year9_maths")


def test_the_first_run_picker_names_countries_it_does_not_print_codes():
    """The curriculum question is the SECOND screen anyone sees, and its dropdown
    printed the raw pack key -- so a parent was asked to choose "AU". Settings,
    reached later and optionally, already spelled out "Australia" from the same
    map, and the maintainer had reported exactly that wording there in August
    ("country has AU Australia??? Why AU?"). The <option> VALUE stays the key,
    because the server matches packs on it; only the text a human reads changes.
    """
    _, c = _client()
    html = c.get("/setup/curriculum").get_data(as_text=True)
    assert '<option value="AU">Australia</option>' in html, html[:600]
    for code, name in (("IN", "India"), ("SG", "Singapore"), ("US", "United States")):
        assert f'<option value="{code}">{name}</option>' in html, code
    assert ">AU<" not in html and ">SG<" not in html, "a bare country code is still shown"


def _client_past_the_setup_gate():
    """A client for testing what happens AFTER setup, not the gate itself.

    This module's _client() deliberately leaves the setup gate live, because
    that is what most of it tests. But the gate is a before_request on EVERY
    path, so with no reachable backend an unknown URL is a 302 to /setup, not a
    404 -- and whether the backend is reachable depends on the machine's real
    config/inference.yaml. That made the 404 tests pass alone and fail in the
    full suite (caught by the release gate, 2026-09-03). Pin the gate open so
    these two test the 404 handler rather than the weather.
    """
    app_mod, c = _client()
    app_mod._SETUP_GATE_BYPASS = True
    return app_mod, c


def test_a_mistyped_address_gets_mentars_own_page_not_werkzeugs():
    """There was no 404 handler at all, so a wrong URL returned the framework
    default -- "The requested URL was not found on the server. If you entered the
    URL manually please check your spelling." -- with no header, no styling and no
    way back. A child who fat-fingers an address should not meet that.
    """
    _, c = _client_past_the_setup_gate()
    r = c.get("/no-such-page-here")
    assert r.status_code == 404
    body = r.get_data(as_text=True)
    assert "requested URL was not found" not in body, "still the Werkzeug default"
    assert "nothing at that address" in body.lower()
    assert 'href="/"' in body, "a dead end must offer a way back"


def test_the_404_page_is_not_the_home_network_refusal_page():
    """not_here.html says the page is being withheld from another DEVICE on the
    home network. Reusing it for a typo would tell someone their own computer had
    refused them something -- alarming, and untrue."""
    _, c = _client_past_the_setup_gate()
    body = c.get("/no-such-page-here").get_data(as_text=True)
    assert "stays on the computer running Mentar" not in body


def test_an_unknown_url_still_goes_to_setup_while_nothing_is_configured():
    """The other half, so the bypass above is not hiding a regression: until a
    model answers, EVERY path belongs to the setup gate -- including one that
    would otherwise 404. A family with nothing configured has exactly one thing
    to do, and a 404 would send them looking for a page instead."""
    app_mod, c = _client()
    app_mod._SETUP_GATE_BYPASS = False
    app_mod._SETUP_GATE_CACHE["ok"] = False
    app_mod._SETUP_GATE_CACHE["checked_at"] = time.monotonic()
    r = c.get("/no-such-page-here")
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/setup"), r.headers["Location"]
