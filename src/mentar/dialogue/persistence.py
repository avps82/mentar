"""Best-effort durable logging for the session FSM (pure move from
dialogue/controller.py, card 406).

The controller treats every persistence call as best-effort: a DB failure must
never block or corrupt a tutoring turn. Both helpers here take the controller
as their first argument (the class keeps thin same-name methods delegating to
them) so the call sites in the state handlers read exactly as before.

Neither helper ever sees child-typed input placed into an LLM prompt — this
module only writes the DURABLE RECORD of what the child said (SAFETY §3.x),
which is the opposite direction of the "child input never reaches the LLM"
RULE (AGENTS.md).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)


def safe_store(ctrl, method: str, *args):
    """Call an optional store method; never let persistence break a turn.

    Returns the call result (e.g. a new row id) or None when the store does
    not implement *method* (lightweight test fakes) or the write fails. This
    mirrors the existing best-effort escalation/BKT persistence: a logging
    failure must never crash a tutoring turn.
    """
    fn = getattr(ctrl._store, method, None)
    if fn is None:
        return None
    try:
        return fn(*args)
    except Exception:
        logger.warning("store.%s failed", method, exc_info=True)
        return None


def write_escalation_fallback(
    ctrl, trigger_class: str, severity: str, trigger_text_verbatim: str
) -> None:
    """A3/A15 — durable escalation logging is safety-critical (SAFETY §3.1);
    `write_escalation` failing must never silently drop the disclosure. Append
    one JSON line to escalation_fallback.log next to the DB file, so a parent
    reading the log directly (or the parent view's degraded banner) can still
    recover it. Best-effort: if even this fails, we've done what we can.
    """
    append_escalation_fallback(
        getattr(ctrl._store, "db_path", None), trigger_class, severity, trigger_text_verbatim
    )


def append_escalation_fallback(
    db_path, trigger_class: str, severity: str, trigger_text_verbatim: str
) -> None:
    """The same sink, for a caller that has no controller (the web app, for text
    typed while frozen)."""
    fallback_path = (
        Path(db_path).parent / "escalation_fallback.log" if db_path else None
    )
    if fallback_path is None:
        return
    line = json.dumps({
        "iso_ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "trigger_class": trigger_class,
        "severity": severity,
        "verbatim_text": trigger_text_verbatim,
    })
    try:
        with open(fallback_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        logger.error("escalation: fallback log write also failed", exc_info=True)
