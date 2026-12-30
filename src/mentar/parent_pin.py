"""Parent PIN gate — Phase-1 authentication (docs/design/PARENT_PIN_GATE.md).

The PIN is stored only as a salted ``hashlib.scrypt`` hash in
``config/parent_pin.yaml`` (gitignored, mode 0600, located by ``mentar.paths``
like the cloud consent record). It is never written in plaintext or logged.

Wrong guesses are counted per request source in a separate file beside it, so
a restart does not forget them. On one laptop the child and the parent share an
address, so a child's guesses can lock the parent out; the parent clears that
from a terminal (``mentar clear-parent-pin-lock``, or ``reset-parent-pin``).
A terminal on the machine is the parent's side of the trust boundary.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from mentar.paths import config_path

# scrypt parameters (design §2.1), about 32 MB and well under a second. They are
# stored in the record, so they can be tuned later.
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16
RECORD_VERSION = 1
# OpenSSL's default memory cap refuses n=2**15 without this.
SCRYPT_MAXMEM = 64 * 1024 * 1024

# Rate-limit constants (design §2.4): N failed verifications from one source
# address within W minutes lock that address for C minutes.
RATE_LIMIT_FAILURES = 5
RATE_LIMIT_WINDOW_MIN = 15
RATE_LIMIT_LOCK_MIN = 30
MIN_PIN_LENGTH = 4

# One attempt at a time: a burst of parallel guesses must not all pass the lock
# check before any of them is counted.
_ATTEMPT_LOCK = threading.Lock()


def pin_path() -> Path:
    """``config/parent_pin.yaml`` — next to the inference config, like the
    consent record, so a packaged build and a source checkout agree."""
    return config_path().parent / "parent_pin.yaml"


# What the parent can switch: True = that action asks for the PIN. Releasing a freeze
# and changing settings are not here: they always ask.
DEFAULT_ASKS = {"lesson": False, "test": True, "pause": True}


def asks_path() -> Path:
    return pin_path().parent / "parent_pin_asks.yaml"


def asks_for(action: str) -> bool:
    """Does ``action`` ask for the PIN? A damaged file asks (fails closed)."""
    path = asks_path()
    if not path.exists():
        return DEFAULT_ASKS[action]
    value = _read_record(path).get(action)
    return value if isinstance(value, bool) else True


def set_asks(asks: dict[str, bool]) -> None:
    _atomic_write(asks_path(), yaml.safe_dump({a: bool(asks[a]) for a in DEFAULT_ASKS}))


def limit_path() -> Path:
    """The per-source failed-guess counter. A sidecar of the PIN record (same
    data dir): a child must not be able to reset it by restarting the server.

    It is NOT the PIN record — deleting it (``clear-parent-pin-lock``) changes
    no session data, transcript or escalation log, and never the PIN itself.
    """
    return pin_path().parent / "parent_pin_limit.json"


def _now() -> float:
    return datetime.now(UTC).timestamp()


def _atomic_write(path: Path, text: str) -> None:
    """Write a file the way ``web.app._resolve_session_key`` writes the
    session key: a per-process temp file chmod'd to 0600 BEFORE the bytes go
    in, then one rename — no 0644 window, no crash-leaked stale tmp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        os.chmod(tmp, 0o600)
        f.write(text)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - filesystem may not support POSIX modes
        pass


def _read_record(path: Path) -> dict[str, Any]:
    """The stored PIN record, or {} for any shape that is not a usable one.

    A corrupt record reads as NO PIN (verification fails closed, the parent is
    told to set the PIN again) — never a crash, and never a bypass.
    """
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def set_pin(pin: str, path: Path | None = None) -> dict[str, Any]:
    """Write the PIN record: a fresh 16-byte salt, a scrypt digest, 0600.

    Setting a PIN is additive — it touches only the record file, never the
    DB transcript or the escalation log (design §2.1).
    """
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.scrypt(
        pin.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
        maxmem=SCRYPT_MAXMEM,
    )
    record = {
        "version": RECORD_VERSION,
        "algorithm": "scrypt",
        "n": SCRYPT_N,
        "r": SCRYPT_R,
        "p": SCRYPT_P,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(digest).decode("ascii"),
        "set_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    p = path or pin_path()
    _atomic_write(p, yaml.safe_dump(record, sort_keys=False))
    return record


def has_pin(path: Path | None = None) -> bool:
    """True when a verifiable record exists. Every malformed shape reads as
    NO PIN, mirroring ``consent.has_cloud_consent``'s posture."""
    rec = _read_record(path or pin_path())
    try:
        base64.b64decode(rec["salt"], validate=True)
        base64.b64decode(rec["hash"], validate=True)
        int(rec["n"])
        int(rec["r"])
        int(rec["p"])
    except (KeyError, TypeError, ValueError, binascii.Error):
        return False
    return True


def record_exists(path: Path | None = None) -> bool:
    """True when a record file is there at all, readable or not. The browser may
    only set a first PIN when there is none: a damaged record is repaired from a
    terminal, not by whoever opens the page."""
    return (path or pin_path()).exists()


def verify_pin(pin: str, path: Path | None = None) -> bool:
    """Constant-time check of ``pin`` against the stored record.

    Recomputes scrypt with the STORED parameters (the record is self-
    describing, §2.1) and compares with ``hmac.compare_digest`` — no timing
    oracle. No record, or a malformed one, is simply False.
    """
    rec = _read_record(path or pin_path())
    if not has_pin(path or pin_path()):
        return False
    try:
        salt = base64.b64decode(rec["salt"], validate=True)
        expected = base64.b64decode(rec["hash"], validate=True)
        n, r, p = int(rec["n"]), int(rec["r"]), int(rec["p"])
    except (KeyError, TypeError, ValueError, binascii.Error):
        return False
    try:
        digest = hashlib.scrypt(
            pin.encode("utf-8"), salt=salt, n=n, r=r, p=p,
            dklen=len(expected), maxmem=SCRYPT_MAXMEM,
        )
    except (ValueError, OverflowError, MemoryError):  # parameters that cannot be run
        return False
    return hmac.compare_digest(digest, expected)


def attempt(pin: str, source: str) -> tuple[str, float]:
    """One guess from ``source``: ``("ok", 0)``, ``("wrong", 0)`` or
    ``("locked", minutes_left)``. A locked source is told the same thing whether
    its guess was right or not."""
    with _ATTEMPT_LOCK:
        locked, minutes = check_lock(source)
        if locked:
            return "locked", minutes
        if verify_pin(pin):
            return "ok", 0.0
        locked, minutes = record_failure(source)
        return ("locked", minutes) if locked else ("wrong", 0.0)


# ── Per-source rate limit (design §2.4) ───────────────────────────────────────
#
# The counter keys on the REQUEST SOURCE, deliberately NOT on the learner:
# loopback is shared by child and parent on one laptop, and limiting per-learner
# would let the child lock out a different learner's parent. The trade (the
# parent can be locked by the child's guesses) is resolved at the TRUST
# BOUNDARY, not in the counter: ``clear_lock`` is a terminal command.


def _read_counter(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def check_lock(
    source: str, path: Path | None = None, now: float | None = None
) -> tuple[bool, float]:
    """``(locked, minutes_remaining)`` for a source address.

    A past lock expiry is read as unlocked; the entry is rewritten lazily so
    the file never claims a lock that has already ended (the parent's UI says
    "locked for X more minutes", so stale locks would lie to them).
    """
    t = _now() if now is None else now
    p = path or limit_path()
    counter = _read_counter(p)
    entry = counter.get(source)
    if not isinstance(entry, dict):
        return False, 0.0
    locked_until = entry.get("locked_until")
    if isinstance(locked_until, (int, float)) and locked_until > t:
        return True, (locked_until - t) / 60.0
    if isinstance(locked_until, (int, float)):
        counter.pop(source, None)
        _atomic_write(p, json.dumps(counter, indent=1, sort_keys=True) + "\n")
    return False, 0.0


def record_failure(
    source: str, path: Path | None = None, now: float | None = None
) -> tuple[bool, float]:
    """Count one failed verification from ``source``.

    Returns ``(locked_now, minutes_locked)`` — locked_now is True once the
    failure count within the window reached the limit and the lock was
    imposed. The counter persists to disk: a server restart must not clear it.
    """
    t = _now() if now is None else now
    p = path or limit_path()
    counter = _read_counter(p)
    entry = counter.get(source)
    if not isinstance(entry, dict):
        entry = {"failures": [], "locked_until": None}
    # Sliding window: drop attempts older than RATE_LIMIT_WINDOW_MIN.
    cutoff = t - RATE_LIMIT_WINDOW_MIN * 60
    entry["failures"] = [
        f for f in entry.get("failures", []) if isinstance(f, (int, float)) and f > cutoff
    ]
    entry["failures"].append(t)
    locked = bool(entry.get("locked_until"))
    if not locked and len(entry["failures"]) >= RATE_LIMIT_FAILURES:
        entry["locked_until"] = t + RATE_LIMIT_LOCK_MIN * 60
        locked = True
    counter[source] = entry
    _atomic_write(p, json.dumps(counter, indent=1, sort_keys=True) + "\n")
    minutes = (entry["locked_until"] - t) / 60.0 if entry.get("locked_until") else 0.0
    return locked, minutes


def clear_lock(source: str | None = None, path: Path | None = None) -> bool:
    """Clear a lock — for ONE source (a parent unlocking their own address) or
    every source (``mentar clear-parent-pin-lock`` from the terminal).

    Deletes only counter data: no PIN record, no transcript, no escalation log.
    Returns True when there was a live lock to clear.
    """
    p = path or limit_path()
    counter = _read_counter(p)
    now = _now()
    had_lock = any(
        isinstance(e, dict) and (e.get("locked_until") or 0) > now
        for name, e in counter.items() if source in (None, name)
    )
    if source is None:
        counter.clear()
    else:
        counter.pop(source, None)
    _atomic_write(p, json.dumps(counter, indent=1, sort_keys=True) + "\n")
    return had_lock
