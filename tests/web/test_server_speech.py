"""Read-aloud for browsers with no voice (web/speech.py and /speak).

    python3 -m pytest tests/web/test_server_speech.py
"""

from __future__ import annotations

import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "tests" / "web"))

from test_curriculum_toggle import _client, _skip_if_no_flask  # noqa: E402

from mentar.web import speech  # noqa: E402


@pytest.mark.skipif(speech.engine() is None, reason="espeak-ng not installed")
def test_speaks_a_wav_on_this_computer():
    _skip_if_no_flask()
    _app, c, _s = _client()
    r = c.post("/speak", data={"text": "Hello there."})
    assert r.status_code == 200 and r.mimetype == "audio/wav" and r.data[:4] == b"RIFF" and len(r.data) > 1000


def test_no_engine_means_404_and_no_flag_on_the_page(monkeypatch):
    _skip_if_no_flask()
    _app, c, _s = _client()
    monkeypatch.setattr(speech.shutil, "which", lambda name: None)
    assert c.post("/speak", data={"text": "Hello"}).status_code == 404
    assert 'name="mentar-speech"' not in c.get("/").get_data(as_text=True)


def test_words_go_in_on_stdin_and_are_capped(monkeypatch):
    seen = {}

    def fake(cmd, input, **kw):
        seen.update(cmd=cmd, text=input.decode())

        class Done:
            stdout = b"RIFFxxxx"
        return Done()

    monkeypatch.setattr(speech.shutil, "which", lambda name: "/usr/bin/espeak-ng")
    monkeypatch.setattr(speech.subprocess, "run", fake)
    hostile = "--version; rm -rf / " + "a" * 9000
    assert speech.synthesize(hostile) == b"RIFFxxxx"
    assert not any("rm -rf" in part for part in seen["cmd"]) and len(seen["text"]) == speech.MAX_CHARS
    assert speech.synthesize("   ") is None


def test_another_website_cannot_make_the_computer_talk():
    _skip_if_no_flask()
    app_mod, _c, _s = _client()
    r = app_mod.app.test_client().post("/speak", data={"text": "hi"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_a_burst_of_clicks_runs_only_a_few_engines_at_once(monkeypatch):
    """Each click is a new request and a pressed-again button does not cancel the old one:
    without a cap, a child hammering read-aloud starts an espeak (and ~17 MB of audio for a
    long passage) per click."""
    import threading
    import time

    running, peak, lock = [0], [0], threading.Lock()

    def slow(cmd, input, **kw):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.15)
        with lock:
            running[0] -= 1

        class Done:
            stdout = b"RIFFxxxx"
        return Done()

    monkeypatch.setattr(speech.shutil, "which", lambda name: "/usr/bin/espeak-ng")
    monkeypatch.setattr(speech.subprocess, "run", slow)
    threads = [threading.Thread(target=speech.synthesize, args=("hello",)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak[0] <= speech.MAX_AT_ONCE < 8


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
