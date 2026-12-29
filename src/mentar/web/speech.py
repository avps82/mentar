"""A voice for computers whose browser has none.

On Linux a browser often lists no speech voices at all (Chrome ignores the system speech
service unless started with a special flag), so read-aloud and spelling dictation would be
silent. When `espeak-ng` is installed, Mentar makes the audio itself, on this computer: no
network, no model. Install it with your package manager (see docs/RUNNING.md).
"""

from __future__ import annotations

import shutil
import subprocess

MAX_CHARS = 6000  # the longest reading passage is about 3,500
_VOICE, _WORDS_PER_MINUTE = "en-gb", "145"  # unhurried, for a child


def engine() -> str | None:
    return shutil.which("espeak-ng")


def synthesize(text: str) -> bytes | None:
    """A WAV of *text*, or None when there is no engine or it failed."""
    binary, text = engine(), (text or "").strip()[:MAX_CHARS]
    if binary is None or not text:
        return None
    try:
        # the words go in on stdin, never on the command line
        done = subprocess.run(
            [binary, "-v", _VOICE, "-s", _WORDS_PER_MINUTE, "--stdin", "--stdout"],
            input=text.encode("utf-8"), capture_output=True, timeout=60, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout or None
